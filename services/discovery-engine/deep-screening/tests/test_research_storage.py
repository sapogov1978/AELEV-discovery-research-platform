"""Real owner persistence and task transport; the compute response is synthetic."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from admission_fixtures import RELEASE, configure
from research_fixtures import ORIGIN, PDF, mixed_source
from semantic_fixtures import accepted_event as semantic_accepted_event
from semantic_fixtures import model_output, publication
from sqlalchemy import text
from test_pipeline_contracts import accepted_event

from alembic import command
from alembic.config import Config
from deep_screening.contracts import PACKAGE_TYPE, SEMANTIC_PROFILE, digest, encode
from deep_screening.model_connector import ModelConnector
from deep_screening.policy_projection import PolicyProjection
from deep_screening.research import Document
from deep_screening.storage import Repository
from deep_screening.worker import run_once


def ready(repository: Repository) -> dict[str, object]:
    event = publication()
    projection = PolicyProjection(repository.engine)
    assert projection.ingest(encode(event), topic="policy.published.v4")
    policy_ref = event["data"]["policy_ref"]
    assert repository.ingest(semantic_accepted_event(policy_ref))
    repository.command(
        "worker",
        "RESUME",
        repository.desired_state("worker")[1],
        "synthetic-test-operator",
        "Disposable owner regression",
    )
    return projection.resolve(policy_ref)


@pytest.mark.parametrize("role", ["SENSOR", "ACTOR", "BOTH"])
def test_collected_binary_bytes_and_owner_admission_commit_with_one_packet(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    configure(tmp_path, monkeypatch)
    subject = ready(repository)
    source = mixed_source()
    sent: list[dict[str, object]] = []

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
        assert body is not None
        envelope = cast(dict[str, object], json.loads(body))
        value = cast(dict[str, object], envelope["input"])
        sent.append(value)
        assert value["semantic_profile"] == SEMANTIC_PROFILE
        assert value["subject_snapshot"] == subject
        observed = datetime.fromisoformat(cast(str, value["observed_at"]))
        assert observed.utcoffset() is not None and observed <= datetime.now(UTC)
        documents = cast(list[dict[str, object]], value["documents"])
        for document in documents:
            if "content_base64" in document:
                assert (
                    digest(base64.b64decode(cast(str, document["content_base64"])))
                    == document["content_digest"]
                )
        selected = next(d for d in documents if d["url"] == ORIGIN + "data.csv")
        return {
            **{
                key: envelope[key]
                for key in (
                    "schema_version",
                    "owner",
                    "task",
                    "request_id",
                    "release_digest",
                )
            },
            "output": model_output(selected, role),
        }

    monkeypatch.setattr(ModelConnector, "_request", request)
    connector = ModelConnector("https://provider.test", RELEASE, 2, 30)
    assert run_once(repository, connector, source, "worker-test")
    assert len(sent) == 1
    with repository.engine.connect() as connection:
        documents = connection.execute(
            text(
                "SELECT url,body,body_digest FROM deep_document_snapshot "
                "ORDER BY recorded_at,snapshot_id"
            )
        ).all()
        assert len(documents) == 7
        for row in documents:
            assert digest(bytes(row.body)) == row.body_digest
            assert bytes(row.body) == source.responses[row.url][2]
        state, result = connection.execute(
            text("SELECT state,result FROM deep_job")
        ).one()
        assert state == "COMPLETED"
        evidence = result["execution_evidence"]
        assert evidence["admission"]["admission_id"] == "synthetic-test-decision"
        assert evidence["task_input"] == sent[0]
        assert evidence["task_response"]["output"]["decision"] == "SUITABLE"
        payload = bytes(
            connection.execute(text("SELECT payload FROM deep_outbox")).scalar_one()
        )
        event = json.loads(payload)
        assert event["type"] == PACKAGE_TYPE
        assert event["data"]["schema_version"] == "5.0.0"
        assert "execution_evidence" not in event["data"]
        point = event["data"]["candidates"][0]["access_points"][0]
        assert point["role"] == role
        expected_output = evidence["task_response"]["output"]
        expected_proofs = expected_output["candidates"][0]["access_points"][0]["proofs"]
        assert point["proofs"] == expected_proofs
        assert b"content_base64" not in payload
    assert not run_once(repository, connector, source, "worker-test")
    assert len(sent) == 1


def test_snapshot_is_idempotent_immutable_and_refuses_an_expired_attempt(
    repository: Repository,
) -> None:
    ready(repository)
    lease = repository.claim("worker-test")
    assert lease is not None
    document = Document(
        ORIGIN + "report.pdf",
        200,
        digest(PDF),
        "",
        (),
        content_type="application/pdf",
        body=PDF,
        headers={"content-type": "application/pdf", "set-cookie": "not retained"},
    )
    identifier = repository.save_document(lease, document, "DOCUMENT")
    assert repository.save_document(lease, document, "DOCUMENT") == identifier
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT body,headers FROM deep_document_snapshot")
        ).one()
        assert bytes(row.body) == PDF
        assert row.headers == {"content-type": "application/pdf"}
    with (
        pytest.raises(Exception, match="SNAPSHOT_IMMUTABLE"),
        repository.engine.begin() as connection,
    ):
        connection.execute(text("DELETE FROM deep_document_snapshot"))
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
        )
    with pytest.raises(ValueError, match="WORK_LEASE_LOST"):
        repository.save_document(
            lease, replace(document, url=ORIGIN + "another.pdf"), "DOCUMENT"
        )


def test_snapshot_body_digest_is_independently_checked_by_postgresql(
    repository: Repository,
) -> None:
    ready(repository)
    lease = repository.claim("worker-test")
    assert lease is not None
    document = Document(ORIGIN, 200, digest(b"different"), "", (), body=PDF)
    with pytest.raises(Exception, match="check constraint"):
        repository.save_document(lease, document, "DOCUMENT")
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_document_snapshot")
            ).scalar_one()
            == 0
        )


def upgrade(repository: Repository) -> None:
    with repository.engine.begin() as connection:
        config = Config()
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def retained_rows(
    repository: Repository, *, tables: tuple[str, ...] | None = None
) -> dict[str, list[str]]:
    with repository.engine.connect() as connection:
        names = tables
        if names is None:
            names = tuple(
                connection.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname=current_schema() AND tablename NOT IN "
                        "('alembic_version','deep_identity','deep_document_snapshot',"
                        "'deep_compute_submission','deep_compute_reconciliation')"
                    )
                )
                .scalars()
                .all()
            )
        return {
            name: list(
                connection.execute(
                    text(
                        f"SELECT (to_jsonb(t)-'failure_count')::text FROM \"{name}\" t "
                        "ORDER BY (to_jsonb(t)-'failure_count')::text"
                    )
                ).scalars()
            )
            for name in names
        }


def test_v7_migration_preserves_prior_queue_bytes_and_pause(
    legacy_repository: Repository,
) -> None:
    assert legacy_repository.ingest(accepted_event())
    before = retained_rows(legacy_repository)
    upgrade(legacy_repository)
    legacy_repository.verify_schema()
    # New history tables belong to later migrations; compare every pre-existing row.
    assert retained_rows(legacy_repository, tables=tuple(before)) == before
    assert legacy_repository.desired_state("worker") == ("PAUSED", 0)
    with legacy_repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_document_snapshot")
            ).scalar_one()
            == 0
        )


def test_v7_migration_refuses_a_foreign_identity_before_schema_changes(
    legacy_repository: Repository,
) -> None:
    with legacy_repository.engine.begin() as connection:
        connection.execute(text("UPDATE deep_identity SET owner='foreign-owner'"))
    with pytest.raises(RuntimeError, match="REFUSING_FOREIGN_DATABASE"):
        upgrade(legacy_repository)
    with legacy_repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "20261029_0006"
        )
        assert (
            connection.execute(
                text("SELECT to_regclass('deep_document_snapshot')")
            ).scalar_one()
            is None
        )
