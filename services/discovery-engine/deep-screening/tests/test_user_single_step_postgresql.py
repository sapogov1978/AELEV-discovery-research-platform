"""Native USER commands use ordinary fenced processing in disposable owner SQL."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from admission_fixtures import RELEASE, configure
from research_fixtures import ORIGIN, Source
from semantic_fixtures import model_output, publication
from sqlalchemy import text

from deep_screening.contracts import (
    SCOPE_V2_TYPE,
    USER_TARGET_ADMITTED_TYPE,
    digest,
    encode,
)
from deep_screening.model_connector import ModelConnector, ModelConnectorError
from deep_screening.policy_projection import PolicyProjection
from deep_screening.publication_review import decide
from deep_screening.single_step import step
from deep_screening.storage import Repository

TARGET = ORIGIN + "research/"
SCOPE_REF = digest(b"explicit synthetic list")


def admitted_user(repository: Repository) -> tuple[str, str]:
    policy = publication()
    assert PolicyProjection(repository.engine).ingest(
        encode(policy), topic="policy.published.v4"
    )
    for kind, subject, data in [
        (
            SCOPE_V2_TYPE,
            "discovery",
            {
                "scope_id": "discovery",
                "scope_revision": 1,
                "mode": "USER_LIST",
                "list_version": 1,
                "list_digest": SCOPE_REF,
                "entry_count": 1,
            },
        ),
        (
            USER_TARGET_ADMITTED_TYPE,
            digest(TARGET.encode()),
            {
                "admission_id": "user-admission:chosen",
                "entry_id": "user-entry:chosen",
                "scope_revision": 1,
                "list_version": 1,
                "list_digest": SCOPE_REF,
                "override_previous_stages": True,
                "origin_id": digest(ORIGIN.encode()),
                "origin_url": ORIGIN,
                "target_id": digest(TARGET.encode()),
                "target_url": TARGET,
                "target_kind": "EXACT_URL",
            },
        ),
    ]:
        assert repository.ingest(
            encode(
                {
                    "specversion": "1.0",
                    "id": (
                        "synthetic-scope-mode"
                        if kind == SCOPE_V2_TYPE
                        else "synthetic-user-admission"
                    ),
                    "source": "urn:aelev:discovery-scope",
                    "type": kind,
                    "subject": subject,
                    "data": data,
                }
            )
        )
    with repository.engine.connect() as connection:
        job_id = connection.execute(text("SELECT job_id FROM deep_job")).scalar_one()
    return cast(str, job_id), cast(str, policy["data"]["policy_ref"])


@pytest.mark.parametrize("decision", ["SUITABLE", "UNSUITABLE", "REVIEW", "UNKNOWN"])
def test_native_user_step_preserves_source_and_uses_explicit_theme(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    configure(tmp_path, monkeypatch)
    job_id, policy_ref = admitted_user(repository)
    sent: list[dict[str, Any]] = []
    source = Source(
        {TARGET: (200, {"content-type": "text/html"}, b"<p>Public fixture state</p>")}
    )
    request_id = str(uuid4())

    def request(
        _self: ModelConnector, path: str, body: bytes | None = None
    ) -> dict[str, object]:
        # Even status must follow durable USER binding, step marker and hold.
        with repository.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM deep_user_policy_binding")
                ).scalar_one()
                == 1
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM deep_user_policy_step")
                ).scalar_one()
                == 1
            )
            assert (
                connection.execute(
                    text("SELECT state FROM deep_publication_review")
                ).scalar_one()
                == "AWAITING_RESULT"
            )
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
        value = envelope["input"]
        sent.append(value)
        assert value["target_url"] == TARGET
        assert value["subject_snapshot"]["policy_ref"] == policy_ref != SCOPE_REF
        assert "target_actions" not in value["subject_snapshot"]
        assert "operator_selection" not in value
        if decision == "UNKNOWN":
            raise ModelConnectorError("DSS_MODEL_UNREACHABLE")
        output: dict[str, Any] = (
            model_output(value["documents"][0], "ACTOR")
            if decision == "SUITABLE"
            else {
                "decision": decision,
                "candidates": [],
                "unknown_scope": "A synthetic bounded processing outcome.",
            }
        )
        return {
            **{key: envelope[key] for key in envelope if key != "input"},
            "output": output,
        }

    monkeypatch.setattr(ModelConnector, "_request", request)
    connector = ModelConnector("https://provider.test", RELEASE, 2, 30)
    kwargs: dict[str, Any] = {
        "review_before_publish": True,
        "user_target": True,
        "target_url": TARGET,
        "policy_ref": policy_ref,
    }
    value = step(
        repository,
        request_id,
        job_id,
        "test operator",
        "One explicitly bound USER fixture",
        connector,
        source,
        **kwargs,
    )
    result = cast(dict[str, Any], value["result"])
    positive = decision == "SUITABLE"
    assert len(sent) == 1
    assert result["genuine_positive_candidate"] is False
    assert result["genuine_user_positive_candidate"] is positive
    assert result["user_confirmation_required"] is positive
    assert result["admission_source"] == "USER_RESEARCH_TARGET"
    assert result["user_target_context"]["policy_ref"] == policy_ref
    assert result["user_target_context"]["source_scope_ref"] == SCOPE_REF
    assert repository.desired_state("worker")[0] == "PAUSED"
    assert repository.next_outbox() is None

    with repository.engine.connect() as connection:
        source_row = connection.execute(
            text(
                "SELECT policy_ref,admission_source,override_previous_stages "
                "FROM deep_acceptance"
            )
        ).one()
        assert tuple(source_row) == (SCOPE_REF, "USER_RESEARCH_TARGET", True)
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 1
        )
        submission_state = connection.execute(
            text("SELECT state FROM deep_compute_submission")
        ).scalar_one()
        assert submission_state == ("UNKNOWN" if decision == "UNKNOWN" else "COMPLETED")
        review_state = connection.execute(
            text("SELECT state FROM deep_publication_review")
        ).scalar_one()
        assert review_state == (
            "PENDING"
            if positive
            else "AWAITING_RESULT"
            if decision == "UNKNOWN"
            else "NOT_REQUIRED"
        )
        raw = connection.execute(
            text("SELECT payload FROM deep_outbox")
        ).scalar_one_or_none()
    if positive:
        assert raw is not None
        payload = bytes(raw)
        event = json.loads(payload)
        assert event["data"]["scope_ref"] == SCOPE_REF
        assert event["data"]["admission"] == {
            "source": "USER_RESEARCH_TARGET",
            "admission_id": "user-admission:chosen",
            "source_event_id": "synthetic-user-admission",
            "source_reference_id": "user-entry:chosen",
            "override_previous_stages": True,
        }
        assert event["data"]["selection"]["source"] == "MODEL"
        review = result["publication_review"]
        decide(
            repository.engine,
            review["review_id"],
            action="APPROVE",
            expected_payload_digest=digest(payload),
            command_id=str(uuid4()),
            actor="test operator",
            rationale="Synthetic packet lifecycle only",
        )
        outgoing = repository.next_outbox()
        assert (
            outgoing is not None and bytes(cast(bytes, outgoing["payload"])) == payload
        )
    else:
        assert raw is None

    calls = list(source.calls)
    replay = step(
        repository,
        request_id,
        job_id,
        "test operator",
        "One explicitly bound USER fixture",
        connector,
        source,
        **kwargs,
    )
    assert replay["result"] == value["result"]
    assert source.calls == calls and len(sent) == 1
    changed: dict[str, Any] = {**kwargs, "policy_ref": digest(b"different policy")}
    with pytest.raises(ValueError, match="SINGLE_STEP_REQUEST_CONFLICT"):
        step(
            repository,
            request_id,
            job_id,
            "test operator",
            "One explicitly bound USER fixture",
            connector,
            source,
            **changed,
        )
    if decision == "UNKNOWN":
        with pytest.raises(
            ValueError, match="DSS_SINGLE_STEP_USER_TARGET_NOT_ELIGIBLE"
        ):
            step(
                repository,
                str(uuid4()),
                job_id,
                "test operator",
                "Never repeat UNKNOWN",
                connector,
                source,
                **kwargs,
            )
        assert source.calls == calls and len(sent) == 1


def test_default_automatic_command_cannot_process_a_user_job(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, _ = admitted_user(repository)
    connector = MagicMock(spec=ModelConnector)
    source = Source({})

    with pytest.raises(ValueError, match="AUTOMATIC_JOB_NOT_ELIGIBLE"):
        step(
            repository,
            str(uuid4()),
            job_id,
            "test operator",
            "Default AS only",
            connector,
            source,
            review_before_publish=True,
        )

    connector.status.assert_not_called()
    assert source.calls == []
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT attempt FROM deep_job")).scalar_one() == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_single_step")
            ).scalar_one()
            == 0
        )
