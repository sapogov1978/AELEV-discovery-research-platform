"""Real owner SQL for staged Scope delivery; no research or model calls."""

from __future__ import annotations

import json
from typing import cast

import pytest
from semantic_fixtures import accepted_event
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from deep_screening.contracts import (
    SCOPE_TYPE,
    SCOPE_V2_TYPE,
    USER_ADMITTED_TYPE,
    USER_REVOKED_TYPE,
    USER_TARGET_ADMITTED_TYPE,
    USER_TARGET_REVOKED_TYPE,
    digest,
    encode,
)
from deep_screening.storage import Repository


def _event(kind: str, subject: str, data: dict[str, object], key: str) -> bytes:
    return encode(
        {
            "specversion": "1.0",
            "id": key,
            "source": "urn:aelev:discovery-scope",
            "type": kind,
            "subject": subject,
            "data": data,
        }
    )


def _mode(major: int, mode: str, revision: int, count: int) -> bytes:
    return _event(
        SCOPE_V2_TYPE if major == 2 else SCOPE_TYPE,
        "discovery",
        {
            "scope_id": "discovery",
            "scope_revision": revision,
            "mode": mode,
            "list_version": revision,
            "list_digest": digest(f"synthetic-list:{revision}".encode()),
            "entry_count": count,
        },
        f"scope:{major}:{revision}:{mode}",
    )


def _admission(major: int, index: int, revision: int = 2) -> bytes:
    origin = f"https://scope-entry-{index}.test/"
    target = origin + "research/" if major == 2 and index == 0 else origin
    data: dict[str, object] = {
        "admission_id": f"user-admission:{major}:{revision}:{index}",
        "entry_id": f"user-entry:{major}:{index}",
        "scope_revision": revision,
        "list_version": revision,
        "list_digest": digest(f"synthetic-list:{revision}".encode()),
        "override_previous_stages": True,
    }
    if major == 2:
        data.update(
            origin_id=digest(origin.encode()),
            origin_url=origin,
            target_id=digest(target.encode()),
            target_url=target,
            target_kind="EXACT_URL" if target != origin else "ORIGIN",
        )
    else:
        data.update(site_id=digest(origin.encode()), site_url=origin)
    return _event(
        USER_TARGET_ADMITTED_TYPE if major == 2 else USER_ADMITTED_TYPE,
        digest(target.encode()),
        data,
        f"admission-event:{major}:{revision}:{index}",
    )


def _scope(repository: Repository) -> dict[str, object]:
    with repository.engine.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT mode,scope_revision,list_version,list_digest,"
                    "pending_revision,pending_entry_count FROM deep_scope_state "
                    "WHERE scope_id='discovery'"
                )
            )
            .mappings()
            .one()
        )


def _active(repository: Repository) -> dict[str, bool]:
    with repository.engine.connect() as connection:
        return {
            cast(str, row["acceptance_id"]): cast(bool, row["active"])
            for row in connection.execute(
                text("SELECT acceptance_id,active FROM deep_acceptance")
            ).mappings()
        }


def _jobs(repository: Repository) -> dict[str, str]:
    with repository.engine.connect() as connection:
        return {
            cast(str, row["acceptance_id"]): cast(str, row["state"])
            for row in connection.execute(
                text("SELECT acceptance_id,state FROM deep_job")
            ).mappings()
        }


def _revoke(admission: bytes, major: int) -> bytes:
    event = cast(dict[str, object], json.loads(admission))
    data = cast(dict[str, object], event["data"])
    return _event(
        USER_TARGET_REVOKED_TYPE if major == 2 else USER_REVOKED_TYPE,
        cast(str, event["subject"]),
        {**data, "reason": "REMOVED_FROM_LIST"},
        "revoke:" + cast(str, event["id"]),
    )


@pytest.mark.parametrize(
    ("major", "mode_first"),
    [(2, True), (2, False), (1, True), (1, False)],
    ids=[
        "v2-mode-first",
        "v2-admissions-first",
        "v1-mode-first",
        "v1-admissions-first",
    ],
)
def test_internet_scope_commits_only_the_complete_list_without_user_jobs(
    repository: Repository, major: int, mode_first: bool
) -> None:
    advance = accepted_event(digest(b"synthetic-policy"))
    advance_data = cast(dict[str, object], json.loads(advance)["data"])
    advance_id = cast(str, advance_data["acceptance_id"])
    assert repository.ingest(advance)
    assert repository.ingest(_mode(major, "INTERNET", 1, 0))
    baseline = _scope(repository)
    admissions = [_admission(major, index) for index in range(3)]
    mode = _mode(major, "INTERNET", 2, 3)
    messages = [mode, *admissions] if mode_first else [*admissions, mode]

    for message in messages[:-1]:
        assert repository.ingest(message)
        current = _scope(repository)
        assert current["scope_revision"] == baseline["scope_revision"] == 1
        assert current["list_digest"] == baseline["list_digest"]
        assert current["mode"] == "INTERNET"
        assert _active(repository)[advance_id] is True
        assert all(
            active is False
            for identifier, active in _active(repository).items()
            if identifier != advance_id
        )
        assert _jobs(repository) == {advance_id: "PENDING"}

    assert repository.ingest(messages[-1])
    current = _scope(repository)
    assert current["scope_revision"] == current["list_version"] == 2
    assert current["list_digest"] == digest(b"synthetic-list:2")
    assert current["mode"] == "INTERNET" and current["pending_revision"] is None
    rows = _active(repository)
    assert rows[advance_id] is True
    assert len(rows) == 4 and sum(rows.values()) == 1
    assert _jobs(repository) == {advance_id: "PENDING"}
    assert all(repository.ingest(message) is False for message in messages)
    assert _scope(repository) == current
    assert _active(repository) == rows
    assert repository.desired_state("worker") == ("PAUSED", 0)


@pytest.mark.parametrize("major", [1, 2], ids=["v1", "v2"])
@pytest.mark.parametrize("mode", ["USER_LIST", "INTERNET_AND_USER_LIST"])
def test_user_admission_priority_and_revocation_keep_the_mode_rules(
    repository: Repository, major: int, mode: str
) -> None:
    advance = accepted_event(digest(b"synthetic-policy"))
    advance_data = cast(dict[str, object], json.loads(advance)["data"])
    advance_id = cast(str, advance_data["acceptance_id"])
    assert repository.ingest(advance)
    event = cast(dict[str, object], json.loads(_admission(major, 0)))
    data = cast(dict[str, object], event["data"])
    site = cast(str, advance_data["site_id"])
    url = cast(str, advance_data["site_url"])
    data.update(site_id=site, site_url=url)
    if major == 2:
        data.update(
            origin_id=site,
            origin_url=url,
            target_id=site,
            target_url=url,
            target_kind="ORIGIN",
        )
    event["subject"] = site
    admission = encode(event)
    user_id = cast(str, data["admission_id"])
    assert repository.ingest(_mode(major, mode, 2, 1))
    assert repository.ingest(admission)
    assert _active(repository) == {advance_id: False, user_id: True}
    assert _jobs(repository) == {advance_id: "CANCELLED", user_id: "PENDING"}

    revocation = _revoke(admission, major)
    assert repository.ingest(revocation)
    assert repository.ingest(revocation) is False
    assert _active(repository) == {
        advance_id: mode == "INTERNET_AND_USER_LIST",
        user_id: False,
    }
    jobs = _jobs(repository)
    assert jobs[user_id] == "CANCELLED"
    assert jobs[advance_id] == (
        "PENDING" if mode == "INTERNET_AND_USER_LIST" else "CANCELLED"
    )
    assert _scope(repository)["mode"] == mode
    assert repository.desired_state("worker") == ("PAUSED", 0)


@pytest.mark.parametrize("major", [1, 2], ids=["v1", "v2"])
def test_revoked_only_admission_stays_inactive_without_a_selected_replacement(
    repository: Repository, major: int
) -> None:
    admission = _admission(major, 0)
    identifier = cast(str, json.loads(admission)["data"]["admission_id"])
    assert repository.ingest(_mode(major, "USER_LIST", 2, 1))
    assert repository.ingest(admission)
    assert _active(repository) == {identifier: True}

    assert repository.ingest(_revoke(admission, major))

    assert _active(repository) == {identifier: False}
    assert _jobs(repository) == {identifier: "CANCELLED"}
    assert repository.desired_state("worker") == ("PAUSED", 0)


def test_empty_replacement_keeps_the_old_admission_history_inactive(
    repository: Repository,
) -> None:
    admission = _admission(2, 0)
    identifier = cast(str, json.loads(admission)["data"]["admission_id"])
    assert repository.ingest(_mode(2, "USER_LIST", 2, 1))
    assert repository.ingest(admission)
    assert _active(repository) == {identifier: True}

    assert repository.ingest(_mode(2, "USER_LIST", 3, 0))

    assert _scope(repository)["scope_revision"] == 3
    assert _active(repository) == {identifier: False}
    assert _jobs(repository) == {identifier: "CANCELLED"}
    assert repository.ingest(admission) is False


def test_another_list_digest_cannot_complete_the_pending_scope(
    repository: Repository,
) -> None:
    assert repository.ingest(_mode(2, "INTERNET", 1, 0))
    assert repository.ingest(_mode(2, "USER_LIST", 2, 3))
    for index in (0, 1):
        assert repository.ingest(_admission(2, index))
    foreign = _admission(2, 3, revision=3)
    foreign_id = cast(str, json.loads(foreign)["data"]["admission_id"])
    assert repository.ingest(foreign)
    assert _scope(repository)["scope_revision"] == 1
    assert _scope(repository)["pending_revision"] == 2
    assert all(active is False for active in _active(repository).values())
    assert not _jobs(repository)

    assert repository.ingest(_admission(2, 2))

    assert _scope(repository)["scope_revision"] == 2
    rows = _active(repository)
    assert rows[foreign_id] is False
    assert sum(rows.values()) == 3
    assert set(_jobs(repository)) == {
        identifier for identifier, active in rows.items() if active
    }


def test_activation_failure_rolls_back_the_final_inbox_event_and_scope(
    repository: Repository,
) -> None:
    assert repository.ingest(_mode(2, "INTERNET", 1, 0))
    assert repository.ingest(_mode(2, "USER_LIST", 2, 3))
    for index in (0, 1):
        assert repository.ingest(_admission(2, index))
    before = _scope(repository)
    before_rows = _active(repository)
    final = _admission(2, 2)
    final_id = cast(str, json.loads(final)["id"])
    with repository.engine.begin() as connection:
        # A real PostgreSQL constraint fails during activation, after the
        # final admission/inbox and pending scope update have been attempted.
        connection.execute(
            text(
                "ALTER TABLE deep_acceptance ADD CONSTRAINT qa_reject_activation "
                "CHECK (NOT active)"
            )
        )
    with pytest.raises(IntegrityError) as failure:
        repository.ingest(final)
    assert getattr(failure.value.orig, "sqlstate", None) == "23514"
    assert _scope(repository) == before
    assert _active(repository) == before_rows
    assert not _jobs(repository)
    with repository.engine.begin() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_inbox WHERE event_id=:id"),
                {"id": final_id},
            ).scalar_one()
            == 0
        )
        connection.execute(
            text("ALTER TABLE deep_acceptance DROP CONSTRAINT qa_reject_activation")
        )

    assert repository.ingest(final)
    assert repository.ingest(final) is False
    assert _scope(repository)["scope_revision"] == 2
    assert len(_jobs(repository)) == 3
    assert all(_active(repository).values())
    assert repository.desired_state("worker") == ("PAUSED", 0)
