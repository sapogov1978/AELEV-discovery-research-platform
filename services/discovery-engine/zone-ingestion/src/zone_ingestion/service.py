"""Application service coordinating acquisition, normalization, diff, and outbox."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .catalog import CzdsClient, CzdsZoneLink, IanaClient
from .domain import (
    delta_batches,
    inspect_normalized_revision,
    iter_revision_delta,
    normalize_zone_file,
)
from .health_heartbeat import progress
from .repository import Revision, RevisionLeaseBusy, ZoneRepository


class ArtifactStore(Protocol):
    def put(self, source: Path, key: str, expected_digest: str) -> str: ...

    def materialize(self, key: str, destination: Path) -> Path: ...

    def digest(self, key: str) -> str: ...

    def delete(self, key: str) -> None: ...


class RevisionPaused(RuntimeError):
    """Raised after a revision reaches an operator-requested safe pause."""


class RevisionCancelled(RuntimeError):
    """Raised after a pre-commit revision accepts operator cancellation."""


class ZoneIngestionService:
    def __init__(
        self,
        repository: ZoneRepository,
        artifacts: ArtifactStore,
        *,
        work_root: Path,
        batch_size: int = 10_000,
        normalize_chunk_records: int = 500_000,
    ) -> None:
        if not 1 <= batch_size <= 10_000:
            raise ValueError("delta batch size must be between 1 and 10000")
        if normalize_chunk_records < 1:
            raise ValueError("normalization chunk size must be positive")
        self._repository = repository
        self._artifacts = artifacts
        self._work_root = work_root
        self._batch_size = batch_size
        self._normalize_chunk_records = normalize_chunk_records
        self._ownership_check: Callable[[], None] | None = None
        self._last_checkpoint: tuple[str, str, float] | None = None
        work_root.mkdir(parents=True, exist_ok=True)

    def sync_iana(self, client: IanaClient) -> int:
        snapshot = client.fetch()
        self._repository.store_catalog(snapshot)
        return len(snapshot.entries)

    def discover_czds_revisions(self, client: CzdsClient) -> tuple[CzdsZoneLink, ...]:
        catalogue = client.catalogue()
        self._repository.reconcile_czds_grants(client.grant_statuses())
        allowed = (
            self._repository.active_granted_zones()
            & self._repository.enabled_delegated_zones()
        )
        self._repository.record_czds_availability(
            {entry.zone_name: entry.url for entry in catalogue}
        )
        links = client.resolve_links(catalogue, allowed)
        self._repository.record_access_verification(
            allowed, {link.zone_name for link in links}
        )
        return links

    def expire_incomplete_downloads(self, now: datetime | None = None) -> int:
        """Remove provider bytes that cannot survive the next UTC revision day."""
        moment = now or datetime.now(UTC)
        cutoff = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        expired = 0
        for item in self._repository.expirable_incomplete_revisions(before=cutoff):
            revision_id = str(item["revision_id"])
            try:
                with self._repository.revision_lease(revision_id):
                    current = self._repository.expirable_incomplete_revisions(
                        before=cutoff, revision_id=revision_id
                    )
                    if not current:
                        continue
                    raw = self._work_root / "spool" / f"{revision_id}.zone"
                    deleted_bytes = (
                        raw.stat().st_size
                        if raw.is_file()
                        else int(current[0]["downloaded_bytes"] or 0)
                    )
                    self._discard_transient_work(revision_id)
                    self._repository.mark_incomplete_revision_expired(
                        revision_id,
                        deleted_bytes=deleted_bytes,
                    )
                    expired += 1
            except RevisionLeaseBusy:
                continue
        return expired

    def verify_restored_state(self) -> int:
        manifests = self._repository.canonical_artifacts()
        if not manifests:
            raise ValueError("restored store has no canonical zone artifacts")
        for manifest in manifests:
            observed = self._artifacts.digest(manifest["object_key"])
            if observed != manifest["artifact_digest"]:
                raise ValueError(
                    f"restored artifact digest mismatch for {manifest['revision_id']}"
                )
        return len(manifests)

    def apply_retention(
        self, *, outbox_payload_retention_seconds: int
    ) -> dict[str, int]:
        """Retain one full revision per zone and compact delivered payloads."""
        if outbox_payload_retention_seconds < 0:
            raise ValueError("outbox payload retention cannot be negative")
        compacted = self._repository.compact_delivered_payloads(
            retention_seconds=outbox_payload_retention_seconds
        )
        deleted = 0
        for manifest in self._repository.retirable_artifacts():
            try:
                with self._repository.revision_lease(manifest["revision_id"]):
                    # A snapshot may have pinned the revision after the first
                    # scan. Recheck under the same lease used by its exporter.
                    if manifest not in self._repository.retirable_artifacts():
                        continue
                    self._artifacts.delete(manifest["object_key"])
                    self._repository.mark_artifact_deleted(
                        manifest["revision_id"], object_key=manifest["object_key"]
                    )
                    deleted += 1
            except RevisionLeaseBusy:
                continue
        return {
            "deleted_artifacts": deleted,
            "compacted_outbox": compacted[0],
            "compacted_quarantine": compacted[1],
        }

    def acquire(
        self,
        client: CzdsClient,
        link: CzdsZoneLink,
        *,
        ownership_check: Callable[[], None] | None = None,
    ) -> Revision:
        self._ownership_check = ownership_check
        self._last_checkpoint = None
        try:
            if ownership_check is not None:
                ownership_check()
            return self._acquire_owned(client, link)
        finally:
            self._ownership_check = None
            self._last_checkpoint = None

    def _acquire_owned(self, client: CzdsClient, link: CzdsZoneLink) -> Revision:
        revision = self._repository.schedule_revision(
            link.zone_name, link.provider_revision
        )
        with self._repository.revision_lease(revision.revision_id):
            self._cleanup_revision_temporary_directories(revision.revision_id)
            return self._acquire_locked(client, link, revision.revision_id)

    def _cleanup_revision_temporary_directories(self, revision_id: str) -> None:
        # Called only while owning this exact revision's advisory lock. Never
        # remove legacy unowned directories, provider spool or saved artifacts.
        valid = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_:"
        if not revision_id or any(char not in valid for char in revision_id):
            raise ValueError("revision work owner is invalid")
        for root, prefix in (
            (self._work_root, f"zone-diff-{revision_id}-"),
            (self._work_root / "normalized", f"zone-normalize-{revision_id}-"),
        ):
            if root.is_dir():
                for path in root.iterdir():
                    if (
                        path.name.startswith(prefix)
                        and path.is_dir()
                        and not path.is_symlink()
                    ):
                        shutil.rmtree(path)

    def _acquire_locked(
        self, client: CzdsClient, link: CzdsZoneLink, revision_id: str
    ) -> Revision:
        revision = self._repository.revision(revision_id)
        if revision.state == "CANCELLED":
            self._discard_transient_work(revision.revision_id)
            return revision
        if revision.state == "PAUSED":
            return revision
        if revision.state in {"COMMITTED", "DIFFING"}:
            return self._resume_delta_locked(revision.revision_id)
        if revision.state in {"OUTBOX_READY", "PUBLISHED"}:
            self._discard_transient_work(revision.revision_id)
            return revision
        raw = self._work_root / "spool" / f"{revision.revision_id}.zone"
        try:
            existing_size = raw.stat().st_size if raw.is_file() else 0
            if link.content_length is not None and existing_size > link.content_length:
                self._discard_transient_work(revision.revision_id)
                existing_size = 0
            self._repository.record_download_progress(
                revision.revision_id,
                expected_bytes=link.content_length,
                downloaded_bytes=existing_size,
                started_at=revision.download_started_at or datetime.now(UTC),
            )
            self._repository.set_revision_state(
                revision.revision_id,
                "DOWNLOADING",
                failure_code=None,
                failure_detail=None,
            )
            reported_bytes = existing_size

            def report_progress(downloaded_bytes: int) -> None:
                nonlocal reported_bytes
                if downloaded_bytes - reported_bytes < 16 * 1024 * 1024:
                    return
                self._repository.record_download_progress(
                    revision.revision_id,
                    expected_bytes=link.content_length,
                    downloaded_bytes=downloaded_bytes,
                )
                reported_bytes = downloaded_bytes

            raw_digest, raw_size, gzip_encoded = client.download(
                link,
                raw,
                checkpoint=lambda: self._checkpoint(revision_id, "DOWNLOADING"),
                progress=report_progress,
            )
            self._repository.record_download_progress(
                revision.revision_id,
                expected_bytes=link.content_length,
                downloaded_bytes=raw_size,
            )
            return self._process_existing_download_locked(
                revision.revision_id,
                raw,
                raw_digest=raw_digest,
                raw_size=raw_size,
                gzip_encoded=gzip_encoded,
                provider_acquired_at=datetime.now(UTC),
            )
        except RevisionPaused:
            raise
        except RevisionCancelled:
            self._discard_transient_work(revision.revision_id)
            raise
        except Exception as error:
            if self._ownership_check is not None:
                self._ownership_check()
            downloaded_bytes = raw.stat().st_size if raw.is_file() else 0
            self._repository.record_download_progress(
                revision.revision_id,
                expected_bytes=link.content_length,
                downloaded_bytes=downloaded_bytes,
            )
            current = self._repository.revision(revision.revision_id)
            recoverable_state = (
                current.state
                if current.state in {"COMMITTED", "DIFFING", "OUTBOX_READY"}
                else "FAILED"
            )
            self._repository.set_revision_state(
                revision.revision_id,
                recoverable_state,
                failure_code=type(error).__name__,
                failure_detail=str(error)[:2000],
            )
            raise

    def _discard_transient_work(self, revision_id: str) -> None:
        for path in (
            self._work_root / "spool" / f"{revision_id}.zone",
            self._work_root / "normalized" / f"{revision_id}.tsv",
        ):
            path.unlink(missing_ok=True)

    def process_existing_download(
        self,
        revision_id: str,
        raw_path: Path,
        *,
        raw_digest: str,
        raw_size: int,
        gzip_encoded: bool,
        provider_acquired_at: datetime,
        expected_delegation_count: int | None = None,
        require_no_rejected_records: bool = False,
    ) -> Revision:
        """Resume from already acquired provider bytes after checking provenance."""
        with self._repository.revision_lease(revision_id):
            return self._process_existing_download_locked(
                revision_id,
                raw_path,
                raw_digest=raw_digest,
                raw_size=raw_size,
                gzip_encoded=gzip_encoded,
                provider_acquired_at=provider_acquired_at,
                expected_delegation_count=expected_delegation_count,
                require_no_rejected_records=require_no_rejected_records,
            )

    def _process_existing_download_locked(
        self,
        revision_id: str,
        raw_path: Path,
        *,
        raw_digest: str,
        raw_size: int,
        gzip_encoded: bool,
        provider_acquired_at: datetime,
        expected_delegation_count: int | None = None,
        require_no_rejected_records: bool = False,
    ) -> Revision:
        observed_size = raw_path.stat().st_size
        observed_digest = _file_digest(raw_path)
        if observed_size != raw_size or observed_digest != raw_digest:
            raise ValueError("existing CZDS file does not match recorded acquisition")
        revision = self._repository.revision(revision_id)
        normalized = self._work_root / "normalized" / f"{revision_id}.tsv"
        self._repository.set_revision_state(
            revision_id,
            "NORMALIZING",
            failure_code=None,
            failure_detail=None,
        )
        if normalized.is_file():
            result = inspect_normalized_revision(normalized)
        else:
            result = normalize_zone_file(
                raw_path,
                normalized,
                zone_name=revision.zone_name,
                gzip_encoded=gzip_encoded,
                chunk_records=self._normalize_chunk_records,
                checkpoint=lambda: self._checkpoint(revision_id, "NORMALIZING"),
                work_owner=revision_id,
            )
        if (
            expected_delegation_count is not None
            and result.delegation_count != expected_delegation_count
        ):
            raise ValueError("TEMPORARY_ZONE_DELEGATION_COUNT_MISMATCH")
        if require_no_rejected_records and result.rejected_record_count:
            raise ValueError("TEMPORARY_ZONE_REJECTED_RECORDS")
        compressed = normalized.with_suffix(".tsv.gz")
        try:
            self._checkpoint(revision_id, "NORMALIZING", force=True)
            artifact_digest = gzip_normalized_artifact(
                normalized,
                compressed,
                checkpoint=lambda: self._checkpoint(revision_id, "NORMALIZING"),
            )
            object_key = (
                f"normalized/{revision.zone_name}/{revision_id}/"
                f"{artifact_digest[7:]}.tsv.gz"
            )
            self._artifacts.put(compressed, object_key, artifact_digest)
            self._checkpoint(revision_id, "NORMALIZING", force=True)
            self._repository.commit_normalized(
                revision_id,
                raw_path=str(raw_path),
                raw_digest=raw_digest,
                raw_size=raw_size,
                raw_gzip_encoded=gzip_encoded,
                object_key=object_key,
                normalized_digest=result.digest,
                normalized_artifact_digest=artifact_digest,
                normalized_artifact_encoding="GZIP",
                delegation_count=result.delegation_count,
                nameserver_record_count=result.nameserver_record_count,
                rejected_record_count=result.rejected_record_count,
                provider_acquired_at=provider_acquired_at,
            )
            committed = self._repository.revision(revision_id)
            self._create_delta_outbox(committed, normalized)
        finally:
            compressed.unlink(missing_ok=True)
        completed = self._repository.revision(revision_id)
        if completed.state in {"OUTBOX_READY", "PUBLISHED"}:
            self._discard_transient_work(revision_id)
        return completed

    def resume_delta(self, revision_id: str) -> Revision:
        """Resume deterministic delta generation from a committed revision."""
        with self._repository.revision_lease(revision_id):
            return self._resume_delta_locked(revision_id)

    def _resume_delta_locked(self, revision_id: str) -> Revision:
        revision = self._repository.revision(revision_id)
        if revision.state not in {"COMMITTED", "DIFFING"}:
            return revision
        if not revision.normalized_object_key:
            raise ValueError("committed revision has no normalized artifact")
        normalized = self._work_root / "normalized" / f"{revision_id}.tsv"
        if not normalized.is_file():
            self._materialize_normalized(revision, normalized)
        # The following delta pass validates the normalized ordering and record
        # shape.  Hash the large artifact here, but do not parse all rows twice.
        if _file_digest(normalized) != revision.normalized_digest:
            raise ValueError("committed normalized artifact failed verification")
        self._create_delta_outbox(revision, normalized)
        completed = self._repository.revision(revision_id)
        if completed.state in {"OUTBOX_READY", "PUBLISHED"}:
            self._discard_transient_work(revision_id)
        return completed

    def _create_delta_outbox(self, revision: Revision, current_path: Path) -> None:
        self._repository.assert_predecessor_delta_ready(revision)
        previous = self._repository.latest_committed_before(revision)
        previous_path: Path | None = None
        temporary_dir = Path(
            tempfile.mkdtemp(
                prefix=f"zone-diff-{revision.revision_id}-", dir=self._work_root
            )
        )
        try:
            if previous is not None:
                if not previous.normalized_object_key:
                    raise ValueError("previous revision has no normalized artifact")
                previous_path = self._materialize_normalized(
                    previous, temporary_dir / "previous.tsv"
                )

            deltas = iter_revision_delta(
                previous_path,
                current_path,
                validate_records=False,
            )
            produced = False
            for batch_index, changes, is_last in delta_batches(
                deltas, batch_size=self._batch_size
            ):
                self._checkpoint(revision.revision_id, "DIFFING", force=True)
                if batch_index < revision.next_checkpoint:
                    produced = True
                    continue
                if previous is not None:
                    added = tuple(
                        change.domain_name
                        for change in changes
                        if change.operation == "ADDED"
                    )
                    removed: set[str] = (
                        self._repository.removed_domains(added) if added else set()
                    )
                    changes = tuple(
                        (
                            replace(change, operation="REINTRODUCED")
                            if change.operation == "ADDED"
                            and change.domain_name in removed
                            else change
                        )
                        for change in changes
                    )
                self._repository.append_delta_batch(
                    revision=revision,
                    previous=previous,
                    batch_index=batch_index,
                    is_last_batch=is_last,
                    changes=changes,
                )
                produced = True
            if not produced:
                self._repository.append_delta_batch(
                    revision=revision,
                    previous=previous,
                    batch_index=0,
                    is_last_batch=True,
                    changes=(),
                )
        finally:
            shutil.rmtree(temporary_dir)

    def _materialize_normalized(self, revision: Revision, destination: Path) -> Path:
        if not revision.normalized_object_key:
            raise ValueError("revision has no normalized artifact")
        if not revision.normalized_artifact_digest:
            raise ValueError("revision has no normalized artifact digest")
        encoded = destination.with_suffix(destination.suffix + ".artifact")
        self._artifacts.materialize(revision.normalized_object_key, encoded)
        try:
            if _file_digest(encoded) != revision.normalized_artifact_digest:
                raise ValueError("normalized artifact failed physical verification")
            if revision.normalized_artifact_encoding == "GZIP":
                with gzip.open(encoded, "rb") as source, destination.open("wb") as sink:
                    shutil.copyfileobj(source, sink, length=1024 * 1024)
                    sink.flush()
                    os.fsync(sink.fileno())
            elif revision.normalized_artifact_encoding == "IDENTITY":
                shutil.copyfile(encoded, destination)
            else:
                raise ValueError("normalized artifact encoding is unsupported")
        finally:
            encoded.unlink(missing_ok=True)
        if _file_digest(destination) != revision.normalized_digest:
            destination.unlink(missing_ok=True)
            raise ValueError("normalized artifact content failed verification")
        return destination

    def _checkpoint(self, revision_id: str, phase: str, *, force: bool = False) -> None:
        progress()
        if self._ownership_check is not None:
            self._ownership_check()
        now = time.monotonic()
        if not force and self._last_checkpoint is not None:
            last_id, last_phase, last_time = self._last_checkpoint
            if last_id == revision_id and last_phase == phase and now - last_time < 1:
                return
        directive = self._repository.checkpoint_run_control(revision_id, phase)
        self._last_checkpoint = (revision_id, phase, now)
        if directive == "PAUSED":
            raise RevisionPaused(revision_id)
        if directive == "CANCELLED":
            raise RevisionCancelled(revision_id)


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def gzip_normalized_artifact(
    source: Path, destination: Path, *, checkpoint: Callable[[], None] | None = None
) -> str:
    digest = hashlib.sha256()
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with source.open("rb") as raw, temporary.open("wb") as target:
            with gzip.GzipFile(
                fileobj=target, mode="wb", filename="", mtime=0
            ) as zipped:
                while chunk := raw.read(1024 * 1024):
                    if checkpoint is not None:
                        checkpoint()
                    zipped.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        with temporary.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return f"sha256:{digest.hexdigest()}"
