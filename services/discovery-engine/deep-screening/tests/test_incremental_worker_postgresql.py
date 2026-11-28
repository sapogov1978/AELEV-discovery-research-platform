"""Actual collector, worker and owner SQL; only source/compute I/O is synthetic."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from admission_fixtures import RELEASE, configure
from research_fixtures import Source
from semantic_fixtures import model_output
from sqlalchemy import text
from test_user_policy_binding_postgresql import bound_step, policy, user_target

from deep_screening.model_connector import ModelConnector
from deep_screening.storage import Repository
from deep_screening.worker import run_once


@pytest.mark.parametrize("first_batch_omission", [False, True])
def test_actual_recursive_collector_continues_to_second_sql_attempt_and_held_packet(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_batch_omission: bool,
) -> None:
    configure(tmp_path, monkeypatch)
    target, policy_ref = user_target(repository), policy(repository)
    request_id, _ = bound_step(repository, target, policy_ref)
    root = target["target_url"]
    origin = root.split("/research/", 1)[0] + "/"
    responses = {
        origin
        + "robots.txt": (
            200,
            {"content-type": "text/plain"},
            b"User-agent: *\nAllow: /\n",
        ),
    }
    for index in range(12):
        url = root if index == 0 else root + f"part-{index}"
        link = f'<a href="part-{index + 1}">Next observation</a>' if index < 11 else ""
        headers = {"content-type": "text/html"}
        if index == 0 and first_batch_omission:
            headers["x-aelev-response-truncated"] = "true"
        responses[url] = (
            200,
            headers,
            f"<p>Independent public observation {index}</p>{link}".encode(),
        )
    source = Source(responses)
    sent: list[dict[str, Any]] = []

    def provider(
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
        envelope = cast(dict[str, Any], json.loads(body))
        task = cast(dict[str, Any], envelope["input"])
        sent.append(task)
        output: dict[str, object] = (
            {
                "decision": "REVIEW",
                "candidates": [],
                "unknown_scope": "Continue observed frontier",
            }
            if len(sent) == 1
            else model_output(task["documents"][-1])
        )
        return {
            **{key: value for key, value in envelope.items() if key != "input"},
            "output": output,
        }

    monkeypatch.setattr(ModelConnector, "_request", provider)
    assert run_once(
        repository,
        ModelConnector("https://provider.test", RELEASE, 2, 30),
        source,
        "single-step:" + request_id,
        target_job_id=target["job_id"],
        step_id=request_id,
    )
    assert [len(task["documents"]) for task in sent] == [8, 4]
    assert [task["collection"]["batch_ordinal"] for task in sent] == [1, 2]
    assert sent[0]["observed_at"] == sent[1]["observed_at"]
    assert (
        any(
            item["reason"] == "SOURCE_TRUNCATED"
            for item in sent[0]["collection"]["omissions"]
        )
        is first_batch_omission
    )
    assert not any(
        item["reason"] == "SOURCE_TRUNCATED"
        for item in sent[1]["collection"]["omissions"]
    )
    assert len(source.calls) == 13
    assert len({url for url, _ in source.calls}) == 13
    with repository.engine.connect() as connection:
        assert tuple(
            connection.execute(
                text("SELECT state,attempt,failure_count FROM deep_job")
            ).one()
        ) == ("COMPLETED", 2, 0)
        assert list(
            connection.execute(
                text("SELECT state FROM deep_compute_submission ORDER BY attempt")
            ).scalars()
        ) == ["COMPLETED", "COMPLETED"]
        assert list(
            connection.execute(
                text("SELECT state FROM deep_research_batch ORDER BY batch_ordinal")
            ).scalars()
        ) == ["APPLIED", "FINAL"]
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_document_snapshot")
            ).scalar_one()
            == 13
        )
        for table in ("deep_package", "deep_outbox"):
            assert (
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                == 1
            )
        review = connection.execute(
            text("SELECT state,event_id,payload_digest FROM deep_publication_review")
        ).one()
        assert review.state == "PENDING" and review.event_id and review.payload_digest
        result = connection.execute(text("SELECT result FROM deep_job")).scalar_one()
        assert result["execution_evidence"]["task_input"] == sent[1]
        packet = json.loads(
            bytes(
                connection.execute(text("SELECT payload FROM deep_outbox")).scalar_one()
            )
        )
        assert packet["data"]["coverage"]["maximum_depth_reached"] == 11
        assert (
            "SOURCE_TRUNCATED" in packet["data"]["coverage"]["unknown_scope"]
        ) is first_batch_omission
        cursor = json.loads(
            bytes(
                connection.execute(
                    text("SELECT cursor_body FROM deep_research_session")
                ).scalar_one()
            )
        )
        assert (
            any(item["reason"] == "SOURCE_TRUNCATED" for item in cursor["omissions"])
            is first_batch_omission
        )
        assert cursor["batch_start_omissions"] == (1 if first_batch_omission else 0)
        assert packet["data"]["candidates"][0]["seed_url"] == root + "part-11"
    assert repository.next_outbox() is None
