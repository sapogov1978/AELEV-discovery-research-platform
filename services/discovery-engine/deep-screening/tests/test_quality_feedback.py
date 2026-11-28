"""Pure bounds and real disposable PostgreSQL history; no inference or live job."""

from __future__ import annotations

import copy
import json
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from research_fixtures import PDF
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from test_research_storage import ready

from deep_screening.compute_journal import Submission, completed
from deep_screening.contracts import digest
from deep_screening.quality_feedback import (
    MAX_CONTEXT_BYTES,
    MAX_URL_CHARS,
    clean_record,
    encoded,
    fingerprint,
    record_feedback,
    select_feedback,
)
from deep_screening.storage import Repository

URL = "https://example.gov/"
EXCERPT = "This project ceased operations after the final public update."
RELEASE = "sha256:" + "a" * 64
POLICY = "sha256:" + "b" * 64
TABLE = "deep_quality_feedback"


def test_feedback_sql_looking_values_are_bound_through_saved_source_and_insert() -> (
    None
):
    value = record()
    untrusted = "untrusted'); SELECT pg_sleep(9); --"
    model_input = {
        "policy_ref": POLICY,
        "documents": [{"url": URL, "text": EXCERPT}],
    }
    value["job_id"] = untrusted
    value["reason"] = untrusted
    value["input"]["material_digest"] = fingerprint(model_input)
    engine = MagicMock(spec=Engine)
    connection = engine.begin.return_value.__enter__.return_value
    saved = connection.execute.return_value
    saved.mappings.return_value.one_or_none.side_effect = [
        None,
        None,
        {"policy_ref": POLICY, "admission_source": "ADVANCE_SCREENING"},
    ]
    saved.scalars.return_value = [
        encoded(
            {"owner": "deep-screening", "task": "SENSOR_SURFACE", "input": model_input}
        )
    ]
    command_id = str(uuid4())
    response = record_feedback(
        cast(Engine, engine),
        value,
        action="APPROVE",
        command_id=command_id,
        actor=untrusted,
        expected_revision=0,
    )
    assert response["revision"] == 1
    calls = connection.execute.call_args_list
    assert all(untrusted not in str(call.args[0]) for call in calls)
    command_query = next(
        call for call in calls if "WHERE command_id=:command" in str(call.args[0])
    )
    assert command_query.args[1] == {"command": command_id}
    case_query = next(
        call for call in calls if "WHERE case_id=:case" in str(call.args[0])
    )
    assert case_query.args[1] == {"case": value["case_id"]}
    source_query = next(
        call
        for call in calls
        if "WHERE job_id=:job AND state='COMPLETED'" in str(call.args[0])
    )
    assert source_query.args[1] == {"job": untrusted}
    insert = next(call for call in calls if "INSERT INTO" in str(call.args[0]))
    parameters = insert.args[1]
    assert parameters["job"] == parameters["actor"] == untrusted
    assert parameters["case"] == value["case_id"]
    assert parameters["command"] == command_id
    assert json.loads(parameters["record"])["reason"] == untrusted
    assert command_id not in str(insert.args[0])
    assert value["case_id"] not in str(insert.args[0])


@pytest.mark.parametrize("field", ["command_id", "case_id", "policy_ref"])
def test_feedback_sql_looking_identity_refuses_before_storage(field: str) -> None:
    value = record()
    command_id = str(uuid4())
    untrusted = "invalid'); SELECT pg_sleep(9); --"
    if field == "command_id":
        command_id = untrusted
    else:
        value[field] = untrusted
    engine = MagicMock(spec=Engine)
    with pytest.raises(ValueError):
        record_feedback(
            cast(Engine, engine),
            value,
            action="APPROVE",
            command_id=command_id,
            actor="test-owner",
            expected_revision=0,
        )
    if field == "policy_ref":
        with pytest.raises(ValueError, match="POLICY_INVALID"):
            select_feedback(cast(Engine, engine), untrusted, "")
    engine.begin.assert_not_called()
    engine.connect.assert_not_called()


def test_feedback_material_hint_changes_only_ranking_not_sql() -> None:
    first, second = record(), record()
    untrusted = "needle'); SELECT pg_sleep(9); --"
    first["reason"] = "ordinary annotation"
    second["reason"] = untrusted
    identifiers = [
        "00000000-0000-4000-8000-000000000001",
        "00000000-0000-4000-8000-000000000002",
    ]
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.all.return_value = [
        {"feedback_id": identifier, "record": value, "action": "APPROVE"}
        for identifier, value in zip(identifiers, [first, second], strict=True)
    ]
    ordinary = select_feedback(cast(Engine, engine), POLICY, "")
    selected = select_feedback(cast(Engine, engine), POLICY, untrusted)
    assert ordinary is not None and selected is not None
    ordinary_examples = cast(list[dict[str, Any]], ordinary["examples"])
    selected_examples = cast(list[dict[str, Any]], selected["examples"])
    assert ordinary_examples[0]["case_id"] == identifiers[0]
    assert selected_examples[0]["case_id"] == identifiers[1]
    first_call, second_call = connection.execute.call_args_list
    assert str(first_call.args[0]) == str(second_call.args[0])
    assert first_call.args[1] == second_call.args[1] == {"policy": POLICY}
    assert POLICY not in str(second_call.args[0])
    assert untrusted not in str(second_call.args[0])


def record() -> dict[str, Any]:
    return {
        "case_id": str(uuid4()),
        "policy_ref": POLICY,
        "job_id": "own-job",
        "input": {
            "url": URL,
            "material_digest": fingerprint({"fixture": "whole saved input"}),
            "excerpt": EXCERPT,
        },
        "correct_labels": ["UNSUITABLE", "REVIEW"],
        "reason": "Owner-approved correction of a false positive.",
    }


def save_input(repository: Repository, invalid: str | None = None) -> dict[str, Any]:
    subject = ready(repository)
    policy = str(subject["policy_ref"])
    lease = repository.claim("feedback-worker")
    assert lease is not None
    job = lease.job_id
    submission = Submission(
        repository.engine, job, lease.attempt, lease.worker_id, RELEASE
    )
    model_input = {
        "target_url": URL,
        "subject_snapshot": subject,
        "documents": [{"url": URL, "text": EXCERPT}],
    }
    value = record()
    value.update(policy_ref=policy, job_id=job)
    if invalid == "input-policy":
        model_input["policy_ref"] = POLICY if policy != POLICY else RELEASE
    elif invalid == "snapshot-policy":
        model_input["subject_snapshot"] = {"policy_ref": RELEASE}
    elif invalid == "borrowed-url":
        model_input["documents"] = [{"url": URL + "other", "text": EXCERPT}]
    elif invalid == "joined-excerpt":
        model_input["documents"] = [
            {"url": URL, "text": "first fragment"},
            {"url": URL, "text": "second fragment"},
        ]
        value["input"]["excerpt"] = "fragment second"
    elif invalid == "legacy":
        model_input.pop("policy_ref", None)
        model_input.pop("subject_snapshot", None)
    elif invalid == "large":
        model_input["documents"] = [{"url": URL, "text": "x" * 6000}]
        value["input"]["excerpt"] = "x" * 6000
    elif invalid == "binary":
        model_input["documents"] = [
            {
                "url": URL,
                "text": "",
                "content_type": "application/pdf",
                "content_base64": b64encode(PDF).decode(),
                "content_digest": digest(PDF),
            }
        ]
        value["input"]["excerpt"] = "Owner transcription; not a machine-verified quote."
    envelope = {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "request_id": "feedback-fixture",
        "release_digest": RELEASE,
        "input": model_input,
    }
    submission.before_send(encoded(envelope))
    if invalid != "incomplete":
        submission.received({"output": {"fixture_only": True}})
        with repository.engine.begin() as connection:
            completed(connection, job, lease.attempt)
    value["input"]["material_digest"] = fingerprint(model_input)
    if invalid == "digest":
        value["input"]["material_digest"] = RELEASE
    elif invalid == "foreign-policy":
        value["policy_ref"] = POLICY if policy != POLICY else RELEASE
    return value


def approve(
    repository: Repository,
    value: dict[str, Any],
    revision: int = 0,
    command_id: str | None = None,
    action: str = "APPROVE",
) -> dict[str, object]:
    return record_feedback(
        repository.engine,
        value,
        action=action,
        command_id=command_id or str(uuid4()),
        actor="synthetic-test-owner",
        expected_revision=revision,
    )


def test_url_bound_matches_provider_without_truncation() -> None:
    value = record()
    prefix = "https://example.gov/"
    value["input"]["url"] = prefix + "a" * (MAX_URL_CHARS - len(prefix))
    before = copy.deepcopy(value)
    assert clean_record(value) == before
    assert value == before
    value["input"]["url"] += "x"
    with pytest.raises(ValueError, match="MATERIAL_INVALID"):
        clean_record(value)


@pytest.mark.parametrize(
    "invalid", ["fragment", "credentials", "broken-host", "digest"]
)
def test_material_provenance_shape_is_closed(invalid: str) -> None:
    value = record()
    if invalid == "digest":
        value["input"]["material_digest"] = "sha256:not-a-digest"
    else:
        value["input"]["url"] = {
            "fragment": URL + "#section",
            "credentials": "https://user:password@example.gov/",
            "broken-host": "https://[invalid",
        }[invalid]
    with pytest.raises(ValueError, match="MATERIAL_INVALID"):
        clean_record(value)


@pytest.mark.parametrize("invalid", ["excerpt-bytes", "reason-bytes", "labels"])
def test_feedback_rejects_unbounded_utf8_and_foreign_labels(invalid: str) -> None:
    value = record()
    if invalid == "excerpt-bytes":
        value["input"]["excerpt"] = "界" * 2001
    elif invalid == "reason-bytes":
        value["reason"] = "界" * 1334
    else:
        value["correct_labels"] = ["REJECT"]
    with pytest.raises(ValueError):
        clean_record(value)


@pytest.mark.parametrize(
    "invalid",
    [
        "incomplete",
        "digest",
        "foreign-policy",
        "input-policy",
        "snapshot-policy",
        "borrowed-url",
        "joined-excerpt",
    ],
)
def test_foreign_or_uncompleted_source_never_creates_feedback(
    repository: Repository, invalid: str
) -> None:
    value = save_input(repository, invalid)
    expected = (
        "OWN_POLICY_MISMATCH" if invalid == "foreign-policy" else "SOURCE_NOT_OBSERVED"
    )
    with pytest.raises(ValueError, match=expected):
        approve(repository, value)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
        )


@pytest.mark.parametrize("legacy", [False, True])
def test_completed_own_input_preserves_exact_source_and_whitespace_quote(
    repository: Repository, legacy: bool
) -> None:
    value = save_input(repository, "legacy" if legacy else None)
    value["input"]["excerpt"] = "This project\n  ceased operations"
    first = approve(repository, value)
    assert first["revision"] == 1
    selected = select_feedback(repository.engine, value["policy_ref"], "")
    assert selected is not None
    example = cast(list[dict[str, Any]], selected["examples"])[0]
    assert example["case_id"] == first["feedback_id"]
    assert example["input"] == value["input"]
    assert example["correct_labels"] == value["correct_labels"]


def test_revisions_revocation_idempotency_and_database_immutability(
    repository: Repository,
) -> None:
    value = save_input(repository)
    command_id = str(uuid4())
    first = approve(repository, value, command_id=command_id)
    assert approve(repository, value, command_id=command_id) == first
    changed: dict[str, Any] = {
        **value,
        "reason": "Reviewed a narrower acceptable label set.",
    }
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        approve(repository, changed, command_id=command_id)
    with pytest.raises(ValueError, match="REVISION_CONFLICT"):
        approve(repository, changed)
    second = approve(repository, changed, revision=1)
    assert second["revision"] == 2
    rebased = copy.deepcopy(changed)
    rebased["input"]["excerpt"] = "This project ceased operations"
    with pytest.raises(ValueError, match="SOURCE_IMMUTABLE"):
        approve(repository, rebased, revision=2)
    revoked = approve(repository, changed, revision=2, action="REVOKE")
    assert revoked["revision"] == 3
    assert select_feedback(repository.engine, value["policy_ref"], "") is None
    with pytest.raises(ValueError, match="NOT_EFFECTIVE"):
        approve(repository, changed, revision=3, action="REVOKE")
    assert approve(repository, changed, revision=3)["revision"] == 4
    with repository.engine.connect() as connection:
        assert connection.execute(
            text(f"SELECT revision,action FROM {TABLE} ORDER BY revision")
        ).all() == [(1, "APPROVE"), (2, "APPROVE"), (3, "REVOKE"), (4, "APPROVE")]
    for sql in (f"UPDATE {TABLE} SET action='REVOKE'", f"DELETE FROM {TABLE}"):
        with (
            pytest.raises(DBAPIError, match="history is immutable"),
            repository.engine.begin() as connection,
        ):
            connection.execute(text(sql))


def test_binary_transcription_stays_bound_to_actual_own_input_and_url(
    repository: Repository,
) -> None:
    value = save_input(repository, "binary")
    assert approve(repository, value)["revision"] == 1
    foreign = copy.deepcopy(value)
    foreign["case_id"] = str(uuid4())
    foreign["input"]["url"] = URL + "foreign.pdf"
    with pytest.raises(ValueError, match="SOURCE_NOT_OBSERVED"):
        approve(repository, foreign)


@pytest.mark.parametrize("large", [False, True])
def test_export_is_stable_policy_scoped_and_bounded(
    repository: Repository,
    large: bool,
) -> None:
    value = save_input(repository, "large" if large else None)
    ids: list[str] = []
    for index in range(6):
        case = copy.deepcopy(value)
        case["case_id"] = str(uuid4())
        case["reason"] = (
            "界" * 1300 if large else "Relevant bounded feedback " + str(index)
        )
        ids.append(str(approve(repository, case)["feedback_id"]))
    first = select_feedback(repository.engine, value["policy_ref"], "relevant")
    assert first is not None
    examples = cast(list[dict[str, Any]], first["examples"])
    assert len(examples) == (3 if large else 4)
    assert first == select_feedback(repository.engine, value["policy_ref"], "relevant")
    assert {e["case_id"] for e in examples} <= set(ids)
    assert len(encoded(first)) <= MAX_CONTEXT_BYTES
    assert select_feedback(repository.engine, RELEASE, "") is None


def test_same_command_for_different_cases_is_serialized_as_conflict(
    repository: Repository,
) -> None:
    value = save_input(repository)
    other = {**value, "case_id": str(uuid4())}
    command_id = str(uuid4())
    rendezvous = Barrier(2)

    def run(case: dict[str, Any]) -> str:
        rendezvous.wait(timeout=5)
        try:
            approve(repository, case, command_id=command_id)
        except ValueError as error:
            return str(error)
        return "APPROVED"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, [value, other]))
    assert sorted(outcomes) == ["APPROVED", "QUALITY_FEEDBACK_IDEMPOTENCY_CONFLICT"]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 1
        )
