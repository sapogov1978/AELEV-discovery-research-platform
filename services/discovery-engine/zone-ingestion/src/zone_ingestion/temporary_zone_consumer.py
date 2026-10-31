"""Durable consumer for expert-produced temporary zone files."""

from __future__ import annotations

import gzip
import hashlib
import io
import logging
import os
from collections.abc import Mapping
from pathlib import Path

from confluent_kafka import Consumer, KafkaError, KafkaException, Message

from .health_heartbeat import operation, progress
from .repository import ZoneRepository
from .service import ZoneIngestionService
from .temporary_zone_contract import (
    TOPIC,
    KafkaCoordinate,
    TemporaryZoneContractError,
    TemporaryZoneSubmission,
    parse_temporary_zone_file,
)

LOGGER = logging.getLogger(__name__)


class TemporaryZoneRejected(ValueError):
    """A deterministic temporary-zone violation that must be quarantined."""


class TemporaryZoneFileProcessor:
    def __init__(
        self,
        repository: ZoneRepository,
        service: ZoneIngestionService,
        *,
        work_root: Path,
    ) -> None:
        self._repository = repository
        self._service = service
        self._work_root = work_root

    def accept(
        self,
        submission: TemporaryZoneSubmission,
        coordinate: KafkaCoordinate,
    ) -> str:
        self._verify_uncompressed_size(submission)
        try:
            revision = self._repository.prepare_temporary_zone_file(
                submission, coordinate
            )
        except ValueError as error:
            if str(error).startswith("TEMPORARY_ZONE_"):
                raise TemporaryZoneRejected(str(error)) from error
            raise
        if revision.state not in {"OUTBOX_READY", "PUBLISHED"}:
            raw_path = self._write_spool(revision.revision_id, submission)
            try:
                revision = self._service.process_existing_download(
                    revision.revision_id,
                    raw_path,
                    raw_digest=submission.content_digest,
                    raw_size=submission.content_size,
                    gzip_encoded=True,
                    provider_acquired_at=submission.observed_at,
                    expected_delegation_count=submission.delegation_count,
                    require_no_rejected_records=True,
                )
            except ValueError as error:
                reason = str(error)
                if reason.startswith("TEMPORARY_ZONE_"):
                    self._repository.reject_temporary_zone_file(
                        submission.event_digest, reason_code=reason
                    )
                    raise TemporaryZoneRejected(reason) from error
                raise
        if revision.state not in {"OUTBOX_READY", "PUBLISHED"}:
            raise RuntimeError("TEMPORARY_ZONE_PROCESSING_INCOMPLETE")
        self._repository.complete_temporary_zone_file(submission.event_digest)
        return revision.revision_id

    @staticmethod
    def _verify_uncompressed_size(submission: TemporaryZoneSubmission) -> None:
        total = 0
        try:
            source = io.BytesIO(submission.compressed_content)
            with gzip.GzipFile(fileobj=source) as stream:
                while chunk := stream.read(1024 * 1024):
                    progress()
                    total += len(chunk)
                    if total > submission.uncompressed_size:
                        raise TemporaryZoneRejected(
                            "TEMPORARY_ZONE_UNCOMPRESSED_SIZE_MISMATCH"
                        )
        except (EOFError, gzip.BadGzipFile, OSError) as error:
            raise TemporaryZoneRejected("TEMPORARY_ZONE_GZIP_INVALID") from error
        if total != submission.uncompressed_size:
            raise TemporaryZoneRejected("TEMPORARY_ZONE_UNCOMPRESSED_SIZE_MISMATCH")

    def _write_spool(
        self, revision_id: str, submission: TemporaryZoneSubmission
    ) -> Path:
        spool = self._work_root / "spool"
        spool.mkdir(parents=True, exist_ok=True)
        destination = spool / f"{revision_id}.zone"
        if destination.is_file():
            if (
                destination.stat().st_size == submission.content_size
                and _file_digest(destination) == submission.content_digest
            ):
                return destination
            raise RuntimeError("TEMPORARY_ZONE_SPOOL_CONFLICT")
        temporary = destination.with_suffix(".zone.tmp")
        try:
            with temporary.open("wb") as stream:
                stream.write(submission.compressed_content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination


class TemporaryZoneFileConsumer:
    def __init__(
        self,
        configuration: Mapping[str, object],
        group_id: str,
        processor: TemporaryZoneFileProcessor,
        repository: ZoneRepository,
        *,
        max_event_bytes: int,
    ) -> None:
        values = dict(configuration)
        values.update(
            {
                "group.id": group_id,
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                "isolation.level": "read_committed",
            }
        )
        self._consumer = Consumer(values)
        self._consumer.subscribe([TOPIC])
        self._processor = processor
        self._repository = repository
        self._max_event_bytes = max_event_bytes
        self._last_poll_error: int | None = None

    def run_once(self, timeout: float) -> bool:
        with operation("kafka"):
            message = self._poll(timeout)
        if message is None:
            return False
        raw = message.value()
        if not isinstance(raw, bytes):
            raw = b"" if raw is None else bytes(raw)
        coordinate = KafkaCoordinate(
            topic=message.topic(),
            partition=message.partition(),
            offset=message.offset(),
        )
        try:
            if len(raw) > self._max_event_bytes:
                raise TemporaryZoneContractError("TEMPORARY_ZONE_EVENT_TOO_LARGE")
            submission = parse_temporary_zone_file(raw)
            revision_id = self._processor.accept(submission, coordinate)
        except (TemporaryZoneContractError, TemporaryZoneRejected) as error:
            reason = str(error)[:128]
            self._repository.quarantine_temporary_zone_file(coordinate, raw, reason)
            LOGGER.error(
                "temporary_zone_file_quarantined",
                extra={
                    "operation": "consume_temporary_zone_file",
                    "outcome": "QUARANTINED",
                    "reason_code": reason,
                    "topic": coordinate.topic,
                    "partition": coordinate.partition,
                    "offset": coordinate.offset,
                },
            )
        else:
            LOGGER.info(
                "temporary_zone_file_accepted",
                extra={
                    "operation": "consume_temporary_zone_file",
                    "outcome": "ACCEPTED",
                    "revision_id": revision_id,
                    "zone_name": submission.zone_name,
                    "topic": coordinate.topic,
                    "partition": coordinate.partition,
                    "offset": coordinate.offset,
                },
            )
        with operation("kafka"):
            self._consumer.commit(message=message, asynchronous=False)
        return True

    def _poll(self, timeout: float) -> Message | None:
        message = self._consumer.poll(timeout)
        if message is None:
            return None
        error = message.error()
        if error is None:
            self._last_poll_error = None
            return message
        if error.code() == KafkaError._PARTITION_EOF:
            return None
        if (
            error.code()
            in {
                KafkaError.UNKNOWN_TOPIC_OR_PART,
                KafkaError._UNKNOWN_TOPIC,
            }
            or error.retriable()
        ):
            if self._last_poll_error != error.code():
                LOGGER.warning(
                    "temporary_zone_input_unavailable",
                    extra={
                        "reason_code": "TEMPORARY_ZONE_INPUT_UNAVAILABLE",
                        "kafka_error_code": error.code(),
                    },
                )
                self._last_poll_error = error.code()
            return None
        raise KafkaException(error)

    def close(self) -> None:
        self._consumer.close()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            progress()
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()
