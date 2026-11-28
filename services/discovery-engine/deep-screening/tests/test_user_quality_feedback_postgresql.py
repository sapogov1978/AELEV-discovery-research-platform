"""USER feedback follows its exact saved thematic context, not Scope identity."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from admission_fixtures import RELEASE, configure
from research_fixtures import Source
from semantic_fixtures import model_output
from sqlalchemy import text
from test_user_single_step_postgresql import SCOPE_REF, TARGET, admitted_user

from deep_screening.contracts import SCOPE_V2_TYPE, encode
from deep_screening.model_connector import ModelConnector
from deep_screening.quality_feedback import (
    fingerprint,
    record_feedback,
    select_feedback,
)
from deep_screening.single_step import step
from deep_screening.storage import Repository

EXCERPT = "Public fixture state"


def feedback_record(job: str, policy_ref: str, model_input: object) -> dict[str, Any]:
    return {
        "case_id": str(uuid4()),
        "policy_ref": policy_ref,
        "job_id": job,
        "input": {
            "url": TARGET,
            "material_digest": fingerprint(model_input),
            "excerpt": EXCERPT,
        },
        "correct_labels": ["REVIEW"],
        "reason": "Operator correction of this exact observed source.",
    }


def record(repository: Repository, value: object, **kwargs: Any) -> dict[str, object]:
    return record_feedback(
        repository.engine,
        value,
        action=kwargs.get("action", "APPROVE"),
        command_id=kwargs.get("command_id", str(uuid4())),
        actor="test operator",
        expected_revision=kwargs.get("expected_revision", 0),
    )


@pytest.fixture
def completed_user(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Repository, dict[str, Any]]:
    configure(tmp_path, monkeypatch)
    job, policy_ref = admitted_user(repository)
    sent: list[dict[str, Any]] = []

    def request(
        _self: ModelConnector, path: str, body: bytes | None = None
    ) -> dict[str, object]:
        if path == "/v1/status":
            return {
                "schema_version": 1,
                "owner": "deep-screening",
                "task": "SENSOR_SURFACE",
                "release_digest": RELEASE,
                "state": "READY",
                "blocker": None,
                "capabilities": ["INFERENCE"],
                "observed_at": datetime.now(UTC).isoformat(),
            }
        assert path == "/v1/infer" and body is not None
        envelope = json.loads(body)
        sent.append(envelope["input"])
        return {
            **{key: value for key, value in envelope.items() if key != "input"},
            "output": model_output(envelope["input"]["documents"][0], "ACTOR"),
        }

    monkeypatch.setattr(ModelConnector, "_request", request)
    outcome = step(
        repository,
        str(uuid4()),
        job,
        "test operator",
        "One explicitly bound USER fixture",
        ModelConnector("https://provider.test", RELEASE, 2, 30),
        Source(
            {
                TARGET: (
                    200,
                    {"content-type": "text/html"},
                    b"<p>Public fixture state</p>",
                )
            }
        ),
        review_before_publish=True,
        user_target=True,
        target_url=TARGET,
        policy_ref=policy_ref,
    )
    assert outcome["state"] == "COMPLETED" and len(sent) == 1
    assert sent[0]["subject_snapshot"]["policy_ref"] == policy_ref != SCOPE_REF
    return repository, feedback_record(job, policy_ref, sent[0])


def test_user_feedback_uses_saved_pms_and_preserves_scope_bytes(
    completed_user: tuple[Repository, dict[str, Any]],
) -> None:
    repository, value = completed_user
    with repository.engine.connect() as connection:
        payload = bytes(
            connection.execute(text("SELECT payload FROM deep_outbox")).scalar_one()
        )
    command = str(uuid4())
    first = record(repository, value, command_id=command)
    assert record(repository, value, command_id=command) == first
    assert select_feedback(repository.engine, value["policy_ref"], "") is not None
    assert select_feedback(repository.engine, SCOPE_REF, "") is None
    assert (
        record(repository, value, action="REVOKE", expected_revision=1)["revision"] == 2
    )
    assert select_feedback(repository.engine, value["policy_ref"], "") is None
    with repository.engine.connect() as connection:
        assert (
            bytes(
                connection.execute(text("SELECT payload FROM deep_outbox")).scalar_one()
            )
            == payload
        )
        assert (
            connection.execute(
                text("SELECT policy_ref FROM deep_acceptance")
            ).scalar_one()
            == SCOPE_REF
        )


@pytest.mark.parametrize("wrong_ref", [SCOPE_REF, "sha256:" + "e" * 64])
def test_user_feedback_cannot_borrow_scope_or_other_policy(
    completed_user: tuple[Repository, dict[str, Any]], wrong_ref: str
) -> None:
    repository, value = completed_user
    value["policy_ref"] = wrong_ref
    with pytest.raises(ValueError, match="OWN_POLICY_MISMATCH"):
        record(repository, value)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_quality_feedback")
            ).scalar_one()
            == 0
        )


def test_user_feedback_remains_available_after_scope_revocation(
    completed_user: tuple[Repository, dict[str, Any]],
) -> None:
    repository, value = completed_user
    assert repository.ingest(
        encode(
            {
                "specversion": "1.0",
                "id": "synthetic-next-scope",
                "source": "urn:aelev:discovery-scope",
                "type": SCOPE_V2_TYPE,
                "subject": "discovery",
                "data": {
                    "scope_id": "discovery",
                    "scope_revision": 2,
                    "mode": "INTERNET",
                    "list_version": 1,
                    "list_digest": SCOPE_REF,
                    "entry_count": 1,
                },
            }
        )
    )
    with repository.engine.connect() as connection:
        assert not connection.execute(
            text("SELECT active FROM deep_acceptance")
        ).scalar_one()
    assert record(repository, value)["revision"] == 1


def test_unbound_user_feedback_never_selects_current_pms(
    repository: Repository,
) -> None:
    job, policy_ref = admitted_user(repository)
    value = feedback_record(job, policy_ref, {"unobserved": "no input sent"})
    with pytest.raises(ValueError, match="OWN_POLICY_MISMATCH"):
        record(repository, value)
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_quality_feedback")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_user_policy_binding")
            ).scalar_one()
            == 0
        )
