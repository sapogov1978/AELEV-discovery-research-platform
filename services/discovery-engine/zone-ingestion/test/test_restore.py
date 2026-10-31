from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from zone_ingestion.artifacts import LocalArtifactStore
from zone_ingestion.catalog import CzdsClient, CzdsZoneLink
from zone_ingestion.repository import Revision, RevisionLeaseBusy, ZoneRepository
from zone_ingestion.service import (
    ArtifactStore,
    ZoneIngestionService,
    gzip_normalized_artifact,
)


class _ManifestRepository:
    def __init__(self, manifests: list[dict[str, str]]) -> None:
        self._manifests = manifests

    def canonical_artifacts(self) -> list[dict[str, str]]:
        return self._manifests


class _DigestStore:
    def __init__(self, digests: dict[str, str]) -> None:
        self._digests = digests

    def digest(self, key: str) -> str:
        return self._digests[key]


class _RetentionRepository:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, str]] = []

    @contextmanager
    def revision_lease(self, revision_id: str) -> Iterator[None]:
        yield

    def retirable_artifacts(self) -> list[dict[str, str]]:
        return [
            {
                "revision_id": "revision-old",
                "object_key": "normalized/com/revision-old.tsv",
            }
        ]

    def mark_artifact_deleted(self, revision_id: str, *, object_key: str) -> None:
        self.deleted.append((revision_id, object_key))

    def compact_delivered_payloads(self, *, retention_seconds: int) -> tuple[int, int]:
        assert retention_seconds == 86_400
        return (12, 3)


class _RetentionStore:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete(self, key: str) -> None:
        self.deleted.append(key)


class _IncompleteRepository:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows
        self.expired: list[tuple[str, int]] = []
        self.cutoff: datetime | None = None
        self.busy = False

    @contextmanager
    def revision_lease(self, revision_id: str) -> Iterator[None]:
        if self.busy:
            raise RevisionLeaseBusy("busy")
        yield

    def expirable_incomplete_revisions(
        self, *, before: datetime, revision_id: str | None = None
    ) -> list[dict[str, object]]:
        self.cutoff = before
        return self.rows

    def mark_incomplete_revision_expired(
        self, revision_id: str, *, deleted_bytes: int
    ) -> None:
        self.expired.append((revision_id, deleted_bytes))


def _service(
    tmp_path: Path,
    repository: object,
    artifacts: object,
) -> ZoneIngestionService:
    return ZoneIngestionService(
        cast(ZoneRepository, repository),
        cast(ArtifactStore, artifacts),
        work_root=tmp_path,
    )


def test_restore_verification_checks_every_canonical_manifest(
    tmp_path: Path,
) -> None:
    manifests = [
        {
            "revision_id": "revision-one",
            "object_key": "normalized/com/revision-one.tsv",
            "digest": "sha256:one",
            "artifact_digest": "sha256:one",
        },
        {
            "revision_id": "revision-two",
            "object_key": "normalized/com/revision-two.tsv",
            "digest": "sha256:two",
            "artifact_digest": "sha256:two",
        },
    ]
    service = _service(
        tmp_path,
        _ManifestRepository(manifests),
        _DigestStore(
            {
                "normalized/com/revision-one.tsv": "sha256:one",
                "normalized/com/revision-two.tsv": "sha256:two",
            }
        ),
    )

    assert service.verify_restored_state() == 2


def test_incomplete_provider_bytes_expire_at_next_utc_day(tmp_path: Path) -> None:
    repository = _IncompleteRepository(
        [{"revision_id": "revision-partial", "downloaded_bytes": 4}]
    )
    raw = tmp_path / "spool" / "revision-partial.zone"
    normalized = tmp_path / "normalized" / "revision-partial.tsv"
    raw.parent.mkdir()
    normalized.parent.mkdir()
    raw.write_bytes(b"partial")
    normalized.write_bytes(b"temporary")
    service = _service(tmp_path, repository, object())

    expired = service.expire_incomplete_downloads(
        datetime(2026, 9, 13, 9, 30, tzinfo=UTC)
    )

    assert expired == 1
    assert repository.cutoff == datetime(2026, 9, 13, tzinfo=UTC)
    assert repository.expired == [("revision-partial", 7)]
    assert not raw.exists()
    assert not normalized.exists()


def test_incomplete_expiry_does_not_delete_an_active_workers_file(
    tmp_path: Path,
) -> None:
    repository = _IncompleteRepository(
        [{"revision_id": "revision-busy", "downloaded_bytes": 4}]
    )
    repository.busy = True
    raw = tmp_path / "spool" / "revision-busy.zone"
    raw.parent.mkdir()
    raw.write_bytes(b"partial")
    service = _service(tmp_path, repository, object())

    assert service.expire_incomplete_downloads(datetime.now(UTC)) == 0
    assert raw.read_bytes() == b"partial"
    assert repository.expired == []


def test_restore_verification_rejects_digest_mismatch(tmp_path: Path) -> None:
    service = _service(
        tmp_path,
        _ManifestRepository(
            [
                {
                    "revision_id": "revision-one",
                    "object_key": "normalized/com/revision-one.tsv",
                    "digest": "sha256:expected",
                    "artifact_digest": "sha256:expected",
                }
            ]
        ),
        _DigestStore({"normalized/com/revision-one.tsv": "sha256:unexpected"}),
    )

    with pytest.raises(ValueError, match="revision-one"):
        service.verify_restored_state()


def test_retention_deletes_only_repository_selected_artifacts(tmp_path: Path) -> None:
    repository = _RetentionRepository()
    artifacts = _RetentionStore()
    service = _service(tmp_path, repository, artifacts)

    result = service.apply_retention(outbox_payload_retention_seconds=86_400)

    assert artifacts.deleted == ["normalized/com/revision-old.tsv"]
    assert repository.deleted == [("revision-old", "normalized/com/revision-old.tsv")]
    assert result == {
        "deleted_artifacts": 1,
        "compacted_outbox": 12,
        "compacted_quarantine": 3,
    }


def test_materialize_normalized_verifies_and_decompresses_gzip(
    tmp_path: Path,
) -> None:
    payload = b"example.com\tns1.example.net,ns2.example.net\n"
    source = tmp_path / "source.tsv"
    compressed = tmp_path / "source.tsv.gz"
    source.write_bytes(payload)
    artifact_digest = gzip_normalized_artifact(source, compressed)
    store = LocalArtifactStore(tmp_path / "artifacts")
    object_key = "normalized/com/revision.tsv.gz"
    store.put(compressed, object_key, artifact_digest)
    revision = Revision(
        revision_id="revision",
        zone_name="com",
        provider_revision="provider",
        previous_revision_id=None,
        state="COMMITTED",
        normalized_object_key=object_key,
        normalized_digest=f"sha256:{hashlib.sha256(payload).hexdigest()}",
        normalized_artifact_digest=artifact_digest,
        normalized_artifact_encoding="GZIP",
        artifact_deleted_at=None,
        delegation_count=1,
        next_checkpoint=0,
        desired_state="RUNNING",
        resume_state=None,
        started_at=datetime.now(UTC),
        provider_acquired_at=datetime.now(UTC),
        committed_at=datetime.now(UTC),
        published_at=None,
    )

    materialized = _service(
        tmp_path / "work", object(), store
    )._materialize_normalized(  # pyright: ignore[reportPrivateUsage]
        revision,
        tmp_path / "restored.tsv",
    )

    assert materialized.read_bytes() == payload


class _CancelledRepository:
    def __init__(self, revision: Revision) -> None:
        self._revision = revision

    def schedule_revision(self, zone_name: str, provider_revision: str) -> Revision:
        return self._revision

    @contextmanager
    def revision_lease(self, revision_id: str) -> Iterator[None]:
        yield

    def revision(self, revision_id: str) -> Revision:
        return self._revision


def test_cancelled_revision_discards_only_uncommitted_work(tmp_path: Path) -> None:
    revision = Revision(
        revision_id="revision-cancelled",
        zone_name="com",
        provider_revision="provider-revision",
        previous_revision_id=None,
        state="CANCELLED",
        normalized_object_key=None,
        normalized_digest=None,
        normalized_artifact_digest=None,
        normalized_artifact_encoding="IDENTITY",
        artifact_deleted_at=None,
        delegation_count=None,
        next_checkpoint=0,
        desired_state="CANCELLED",
        resume_state="DOWNLOADING",
        started_at=datetime.now(UTC),
        provider_acquired_at=None,
        committed_at=None,
        published_at=None,
    )
    raw = tmp_path / "spool" / "revision-cancelled.zone"
    normalized = tmp_path / "normalized" / "revision-cancelled.tsv"
    raw.parent.mkdir()
    normalized.parent.mkdir()
    raw.write_bytes(b"partial raw bytes")
    normalized.write_bytes(b"partial normalized bytes")
    service = _service(tmp_path, _CancelledRepository(revision), object())

    observed = service.acquire(
        cast(CzdsClient, object()),
        CzdsZoneLink(
            zone_name="com",
            url="https://czds-download-api.icann.org/czds/downloads/com.zone",
            provider_revision="provider-revision",
            content_length=None,
        ),
    )

    assert observed.state == "CANCELLED"
    assert not raw.exists()
    assert not normalized.exists()


def test_published_revision_discards_only_transient_work(tmp_path: Path) -> None:
    revision = Revision(
        revision_id="revision-published",
        zone_name="com",
        provider_revision="provider-revision",
        previous_revision_id=None,
        state="PUBLISHED",
        normalized_object_key="normalized/com/canonical.tsv",
        normalized_digest="sha256:canonical",
        normalized_artifact_digest="sha256:canonical",
        normalized_artifact_encoding="IDENTITY",
        artifact_deleted_at=None,
        delegation_count=1,
        next_checkpoint=1,
        desired_state="RUNNING",
        resume_state=None,
        started_at=datetime.now(UTC),
        provider_acquired_at=datetime.now(UTC),
        committed_at=datetime.now(UTC),
        published_at=datetime.now(UTC),
    )
    raw = tmp_path / "spool" / "revision-published.zone"
    normalized = tmp_path / "normalized" / "revision-published.tsv"
    unrelated = tmp_path / "spool" / "unrelated.zone"
    raw.parent.mkdir()
    normalized.parent.mkdir()
    raw.write_bytes(b"completed raw bytes")
    normalized.write_bytes(b"completed normalized bytes")
    unrelated.write_bytes(b"keep")
    service = _service(tmp_path, _CancelledRepository(revision), object())

    observed = service.acquire(
        cast(CzdsClient, object()),
        CzdsZoneLink(
            zone_name="com",
            url="https://czds-download-api.icann.org/czds/downloads/com.zone",
            provider_revision="provider-revision",
            content_length=None,
        ),
    )

    assert observed.state == "PUBLISHED"
    assert not raw.exists()
    assert not normalized.exists()
    assert unrelated.read_bytes() == b"keep"
