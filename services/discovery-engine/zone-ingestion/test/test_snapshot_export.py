# pyright: reportPrivateUsage=false
"""Authorized bounded snapshot export in an isolated owner's PostgreSQL."""

import gzip
import json
import os
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from aelev_delivery.journal import DeliveryJournal, sha, unpack
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from alembic import command
from alembic.config import Config
from zone_ingestion.artifacts import LocalArtifactStore
from zone_ingestion.catalog import TldEntry, TldSnapshot
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.schema import zone_revision
from zone_ingestion.service import ZoneIngestionService
from zone_ingestion.snapshot_export import export


@pytest.fixture
def source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[ZoneRepository, ZoneIngestionService]]:
    url = os.getenv("AELEV_ZIS_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("isolated PostgreSQL required")
    parsed = make_url(url)
    if parsed.host != "127.0.0.1" or parsed.database != "zone_performance_test":
        pytest.skip("refusing a non-isolated store")
    name = "zone_delivery_test_" + uuid.uuid4().hex
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(parsed.set(database=name))
    try:
        url_file = tmp_path / "test-database-url"
        url_file.write_text(
            parsed.set(database=name).render_as_string(hide_password=False)
        )
        url_file.chmod(0o600)
        monkeypatch.setenv("AELEV_ZIS_DATABASE_URL_FILE", str(url_file))
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        config.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        command.upgrade(config, "head")
        repo = ZoneRepository(engine)
        repo.store_catalog(
            TldSnapshot("2026100600", sha(b"catalog"), (TldEntry("gov"),))
        )
        repo.set_zone_enabled("gov", True)
        repo.put_grant(
            zone_name="gov",
            expires_at=datetime.now(UTC) + timedelta(days=1),
            minimum_interval_seconds=86400,
        )
        normalized = (
            b"a.gov\tns.example.gov\nb.gov\tns.example.gov\nc.gov\tns.example.gov\n"
        )
        packed = gzip.compress(normalized, mtime=0)
        file = tmp_path / "input.gz"
        file.write_bytes(packed)
        artifacts = LocalArtifactStore(tmp_path / "artifacts")
        artifacts.put(file, "baseline.gz", sha(packed))
        with engine.begin() as connection:
            connection.execute(
                zone_revision.insert().values(
                    revision_id="gov-revision",
                    zone_name="gov",
                    provider_revision="test",
                    state="PUBLISHED",
                    normalized_object_key="baseline.gz",
                    normalized_digest=sha(normalized),
                    normalized_artifact_digest=sha(packed),
                    normalized_artifact_encoding="GZIP",
                    delegation_count=3,
                    committed_at=datetime.now(UTC),
                )
            )
        yield repo, ZoneIngestionService(repo, artifacts, work_root=tmp_path / "work")
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()


def test_disabled_zone_cannot_export_despite_an_active_grant(
    source: tuple[ZoneRepository, ZoneIngestionService],
) -> None:
    repo, service = source
    repo.set_zone_enabled("gov", False)
    with pytest.raises(ValueError, match="SNAPSHOT_REQUIRES_ACTIVE_CZDS_GRANT"):
        export(repo, service, "gov", batch_size=1)


def test_partial_export_resumes_with_identical_stream_and_digest(
    source: tuple[ZoneRepository, ZoneIngestionService],
) -> None:
    repo, service = source
    started = datetime.now(UTC)
    first = export(repo, service, "gov", batch_size=1, max_batches=1)
    assert first["state"] == "EXPORTING"
    assert first["exported_batches"] == 1
    journal = DeliveryJournal(repo._engine, "zone-ingestion")
    initial = journal.packet(journal.due()[0])
    chunk = json.loads(unpack(bytes(journal.due()[0]["payload"])))
    assert chunk["time"] == chunk["data"]["recorded_at"]
    assert started <= datetime.fromisoformat(chunk["time"]) <= datetime.now(UTC)
    assert chunk["time"] != chunk["data"]["revision_recorded_at"]
    with pytest.raises(ValueError, match="BATCH_SIZE_CONFLICT"):
        export(repo, service, "gov", batch_size=2)
    second = export(repo, service, "gov", batch_size=1)
    assert second["state"] == "COMPLETE"
    assert second["snapshot_id"] == first["snapshot_id"]
    assert journal.packet(journal.due()[0]) == initial
    assert journal.verify_archive() == 3
    assert export(repo, service, "gov", batch_size=1)["exported_batches"] == 0


def test_expired_grant_cannot_export_or_resume(
    source: tuple[ZoneRepository, ZoneIngestionService],
) -> None:
    repo, service = source
    with repo._engine.begin() as connection:
        connection.execute(text("UPDATE zone_access_grant SET state='INACTIVE'"))
    with pytest.raises(ValueError, match="ACTIVE_CZDS_GRANT"):
        export(repo, service, "gov")


def test_artifact_corruption_is_not_archived(
    source: tuple[ZoneRepository, ZoneIngestionService],
) -> None:
    repo, service = source
    with repo._engine.begin() as connection:
        connection.execute(
            text("UPDATE zone_revision SET normalized_artifact_digest=:digest"),
            {"digest": sha(b"wrong")},
        )
    with pytest.raises(ValueError, match="ARTIFACT_DIGEST_MISMATCH"):
        export(repo, service, "gov")
    assert DeliveryJournal(repo._engine, "zone-ingestion").due() == []
