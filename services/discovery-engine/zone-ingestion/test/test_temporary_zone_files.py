from __future__ import annotations

import base64
import gzip
import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
from aelev_contracts import validation
from sqlalchemy import create_engine, insert, select

from zone_ingestion.artifacts import LocalArtifactStore
from zone_ingestion.catalog import TldEntry, TldSnapshot
from zone_ingestion.repository import Revision, ZoneRepository
from zone_ingestion.schema import (
    metadata,
    temporary_zone_file_inbox,
    zone_revision,
)
from zone_ingestion.service import ZoneIngestionService
from zone_ingestion.temporary_zone_consumer import (
    TemporaryZoneFileProcessor,
    TemporaryZoneRejected,
)
from zone_ingestion.temporary_zone_contract import (
    EVENT_TYPE,
    KafkaCoordinate,
    TemporaryZoneSubmission,
    parse_temporary_zone_file,
)


def _submission(*, previous: str | None = None) -> TemporaryZoneSubmission:
    content = gzip.compress(b"EXAMPLE.TEST. 300 IN NS NS1.EXAMPLE.TEST.\n", mtime=0)
    return TemporaryZoneSubmission(
        event_id="00000000-0000-4000-8000-000000000010",
        event_source="urn:aelev:deep-screening",
        event_digest="sha256:" + "1" * 64,
        temporary_zone_file_id="temporary-zone-1",
        zone_name="test",
        previous_temporary_zone_file_id=previous,
        source_frontier_id="frontier-1",
        source_page_url="https://source.example/page",
        source_snapshot_digest="sha256:" + "2" * 64,
        observed_at=datetime(2026, 10, 15, tzinfo=UTC),
        content_digest="sha256:" + hashlib.sha256(content).hexdigest(),
        content_size=len(content),
        uncompressed_size=42,
        delegation_count=1,
        compressed_content=content,
    )


def _repository() -> ZoneRepository:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            revision="2026101500",
            digest="sha256:" + "0" * 64,
            entries=(TldEntry("test"),),
        )
    )
    return repository


def test_contract_decodes_exact_gzip_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        validation,
        "CONTRACT_ROOT",
        Path(__file__).resolve().parents[1] / "contracts",
    )
    submission = _submission()
    data: dict[str, object] = {
        "schema_version": "1.0.0",
        "recorded_at": "2026-10-15T00:00:00Z",
        "provenance": {
            "owner_context": "DEEP_SCREENING",
            "producer_id": "deep-screening",
            "producer_version": "0.1.0",
            "input_refs": [],
        },
        "temporary_zone_file_id": submission.temporary_zone_file_id,
        "zone_name": submission.zone_name,
        "source_frontier_id": submission.source_frontier_id,
        "source_page_url": submission.source_page_url,
        "source_snapshot_digest": submission.source_snapshot_digest,
        "observed_at": submission.observed_at.isoformat(),
        "content_encoding": "GZIP_BASE64",
        "content_digest": submission.content_digest,
        "content_size": submission.content_size,
        "uncompressed_size": submission.uncompressed_size,
        "delegation_count": submission.delegation_count,
        "content": base64.b64encode(submission.compressed_content).decode(),
    }
    event = {
        "specversion": "1.0",
        "id": submission.event_id,
        "source": submission.event_source,
        "type": EVENT_TYPE,
        "time": "2026-10-15T00:00:00Z",
        "subject": submission.zone_name,
        "datacontenttype": "application/json",
        "dataschema": (
            "https://schemas.aelev.dev/events/v1" "#/$defs/TemporaryZoneFileSubmitted"
        ),
        "correlationid": "00000000-0000-4000-8000-000000000011",
        "causationid": "00000000-0000-4000-8000-000000000012",
        "traceparent": "00-00000000000000000000000000000001-0000000000000001-01",
        "data": data,
    }

    parsed = parse_temporary_zone_file(
        json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
    )

    assert parsed.zone_name == "test"
    assert parsed.compressed_content == submission.compressed_content


def test_repository_accepts_idempotent_temporary_revision() -> None:
    repository = _repository()
    submission = _submission()
    coordinate = KafkaCoordinate("discovery.temporary-zone-files.v1", 0, 7)

    first = repository.prepare_temporary_zone_file(submission, coordinate)
    repeated = repository.prepare_temporary_zone_file(submission, coordinate)

    assert first.revision_id == repeated.revision_id
    assert first.source_kind == "EXPERT_TEMPORARY"
    with repository._engine.connect() as connection:  # pyright: ignore[reportPrivateUsage]
        inbox = connection.execute(select(temporary_zone_file_inbox)).mappings().one()
    assert inbox["state"] == "PROCESSING"
    assert inbox["source_frontier_id"] == "frontier-1"


def test_repository_rejects_temporary_file_for_czds_covered_zone() -> None:
    repository = _repository()
    now = datetime(2026, 10, 15, tzinfo=UTC)
    with repository._engine.begin() as connection:  # pyright: ignore[reportPrivateUsage]
        connection.execute(
            insert(zone_revision).values(
                revision_id="authoritative",
                zone_name="test",
                provider_revision="czds-1",
                source_kind="ICANN_CZDS",
                state="PUBLISHED",
                started_at=now,
                updated_at=now,
            )
        )

    with pytest.raises(ValueError, match="ALREADY_COVERED_BY_CZDS"):
        repository.prepare_temporary_zone_file(
            _submission(),
            KafkaCoordinate("discovery.temporary-zone-files.v1", 0, 8),
        )


def test_processor_runs_temporary_file_through_zone_delta_pipeline(
    tmp_path: Path,
) -> None:
    validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]
    validation.CONTRACT_ROOT = Path(__file__).resolve().parents[1] / "contracts"
    repository = _repository()
    service = ZoneIngestionService(
        repository,
        LocalArtifactStore(tmp_path / "artifacts"),
        work_root=tmp_path / "work",
    )
    repository.revision_lease = Mock(  # type: ignore[method-assign]
        return_value=nullcontext()
    )
    repository.checkpoint_run_control = Mock(  # type: ignore[method-assign]
        return_value="RUNNING"
    )
    processor = TemporaryZoneFileProcessor(
        repository,
        service,
        work_root=tmp_path / "work",
    )
    submission = _submission()

    revision_id = processor.accept(
        submission,
        KafkaCoordinate("discovery.temporary-zone-files.v1", 0, 11),
    )

    revision = repository.revision(revision_id)
    assert revision.state == "OUTBOX_READY"
    assert revision.source_kind == "EXPERT_TEMPORARY"
    assert revision.delegation_count == 1
    zone = repository.zone("test")
    assert zone["latest_revision"] is None
    assert zone["current_revision"] is None
    assert zone["latest_temporary_revision"]["revision_id"] == revision_id
    with repository._engine.connect() as connection:  # pyright: ignore[reportPrivateUsage]
        inbox = connection.execute(select(temporary_zone_file_inbox)).mappings().one()
    assert inbox["state"] == "ACCEPTED"


def test_processor_verifies_size_and_passes_strict_normalization(
    tmp_path: Path,
) -> None:
    submission = _submission()
    repository = Mock()
    repository.prepare_temporary_zone_file.return_value = Revision(
        revision_id="revision-1",
        zone_name="test",
        provider_revision="temporary-zone-1",
        previous_revision_id=None,
        state="SCHEDULED",
        normalized_object_key=None,
        normalized_digest=None,
        normalized_artifact_digest=None,
        normalized_artifact_encoding="IDENTITY",
        artifact_deleted_at=None,
        delegation_count=None,
        next_checkpoint=0,
        desired_state="RUNNING",
        resume_state=None,
        started_at=datetime.now(UTC),
        provider_acquired_at=None,
        committed_at=None,
        published_at=None,
        source_kind="EXPERT_TEMPORARY",
    )
    service = Mock()
    service.process_existing_download.return_value = replace(
        repository.prepare_temporary_zone_file.return_value,
        state="OUTBOX_READY",
    )
    processor = TemporaryZoneFileProcessor(
        cast(ZoneRepository, repository),
        cast(ZoneIngestionService, service),
        work_root=tmp_path,
    )

    assert (
        processor.accept(
            submission, KafkaCoordinate("discovery.temporary-zone-files.v1", 0, 9)
        )
        == "revision-1"
    )
    assert service.process_existing_download.call_args.kwargs == {
        "raw_digest": submission.content_digest,
        "raw_size": submission.content_size,
        "gzip_encoded": True,
        "provider_acquired_at": submission.observed_at,
        "expected_delegation_count": 1,
        "require_no_rejected_records": True,
    }
    repository.complete_temporary_zone_file.assert_called_once_with(
        submission.event_digest
    )


def test_processor_rejects_gzip_size_mismatch(tmp_path: Path) -> None:
    submission = _submission()
    invalid = replace(submission, uncompressed_size=1)
    processor = TemporaryZoneFileProcessor(
        cast(ZoneRepository, Mock()),
        cast(ZoneIngestionService, Mock()),
        work_root=tmp_path,
    )

    with pytest.raises(TemporaryZoneRejected, match="UNCOMPRESSED_SIZE_MISMATCH"):
        processor.accept(
            invalid, KafkaCoordinate("discovery.temporary-zone-files.v1", 0, 10)
        )
