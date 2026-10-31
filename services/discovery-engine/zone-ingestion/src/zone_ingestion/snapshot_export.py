# pyright: reportPrivateUsage=false
"""Pin and stream the last authorized snapshot into reproducible Kafka input."""

from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aelev_delivery.journal import (
    SNAPSHOT_TOPIC,
    ZERO,
    DeliveryJournal,
    event_bytes,
    identity,
    sha,
)
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    text,
)

if TYPE_CHECKING:
    from .repository import ZoneRepository
    from .service import ZoneIngestionService


def tables_v1(metadata: MetaData) -> None:
    Table(
        "delivery_snapshot_export",
        metadata,
        Column("snapshot_id", String(160), primary_key=True),
        Column("zone_name", String(253), nullable=False),
        Column("revision_id", String(160), nullable=False),
        Column("revision_digest", String(71), nullable=False),
        Column("revision_recorded_at", DateTime(timezone=True), nullable=False),
        Column("delegation_count", BigInteger, nullable=False),
        Column("batch_size", Integer, nullable=False),
        Column("next_index", Integer, nullable=False, server_default="0"),
        Column("previous_chunk_digest", String(71), nullable=False),
        Column("state", String(32), nullable=False, server_default="EXPORTING"),
    )


def export(
    repository: ZoneRepository,
    service: ZoneIngestionService,
    zone: str,
    *,
    batch_size: int = 1000,
    max_batches: int | None = None,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 10000:
        raise ValueError("SNAPSHOT_BATCH_LIMIT")
    if max_batches is not None and max_batches < 1:
        raise ValueError("SNAPSHOT_BATCH_LIMIT")
    journal = DeliveryJournal(repository._engine, "zone-ingestion")
    if zone not in repository.active_granted_zones():
        raise ValueError("SNAPSHOT_REQUIRES_ACTIVE_CZDS_GRANT")
    with repository._engine.begin() as connection:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,5))"),
            {"zone": zone},
        )
        existing = (
            connection.execute(
                text(
                    "SELECT * FROM delivery_snapshot_export WHERE zone_name=:zone "
                    "AND state='EXPORTING' ORDER BY revision_recorded_at LIMIT 1"
                ),
                {"zone": zone},
            )
            .mappings()
            .one_or_none()
        )
        if existing is None:
            revision = (
                connection.execute(
                    text(
                        "SELECT * FROM zone_revision WHERE zone_name=:zone AND "
                        "state='PUBLISHED' AND artifact_deleted_at IS NULL ORDER BY"
                        " committed_at DESC LIMIT 1"
                    ),
                    {"zone": zone},
                )
                .mappings()
                .one_or_none()
            )
            if revision is None:
                raise ValueError("SNAPSHOT_RETAINED_REVISION_UNAVAILABLE")
            # Pin and retention share the revision lock. A cleanup which won
            # before this transaction must finish before a pin is recorded.
            if not connection.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:revision,0))"),
                {"revision": revision["revision_id"]},
            ).scalar_one():
                raise ValueError("SNAPSHOT_REVISION_BUSY")
            retained = connection.execute(
                text(
                    "SELECT 1 FROM zone_revision WHERE revision_id=:id "
                    "AND artifact_deleted_at IS NULL"
                ),
                {"id": revision["revision_id"]},
            ).scalar_one_or_none()
            if retained is None:
                raise ValueError("SNAPSHOT_RETAINED_REVISION_UNAVAILABLE")
            snapshot_id = identity(
                "zone-baseline:" + str(revision["revision_id"]) + ":" + str(batch_size)
            )
            connection.execute(
                text(
                    "\n                INSERT INTO "
                    "delivery_snapshot_export(snapshot_id,zone_name,revision_id,revision_digest,"
                    "\n                    "
                    "revision_recorded_at,delegation_count,previous_chunk_digest,batch_size)"
                    "\n                VALUES "
                    "(:id,:zone,:revision,:digest,:stamp,:count,:zero,:size)"
                    "\n                ON CONFLICT DO NOTHING\n            "
                ),
                {
                    "id": snapshot_id,
                    "zone": zone,
                    "revision": revision["revision_id"],
                    "digest": revision["normalized_digest"],
                    "stamp": revision["committed_at"],
                    "count": revision["delegation_count"],
                    "zero": ZERO,
                    "size": batch_size,
                },
            )
            existing = (
                connection.execute(
                    text(
                        "SELECT * FROM delivery_snapshot_export WHERE snapshot_id=:id"
                    ),
                    {"id": snapshot_id},
                )
                .mappings()
                .one()
            )
        pinned = dict(existing)
        if pinned["batch_size"] != batch_size:
            raise ValueError("SNAPSHOT_RESUME_BATCH_SIZE_CONFLICT")
        manifest = (
            connection.execute(
                text(
                    "SELECT "
                    "normalized_object_key,normalized_artifact_digest,normalized_artifact_encoding"
                    " FROM zone_revision WHERE revision_id=:id AND "
                    "artifact_deleted_at IS NULL"
                ),
                {"id": pinned["revision_id"]},
            )
            .mappings()
            .one()
        )
    if pinned["state"] == "COMPLETE":
        return {
            "snapshot_id": pinned["snapshot_id"],
            "state": "COMPLETE",
            "exported_batches": 0,
        }
    # Session lock protects the export cursor without a transaction spanning S3.
    with (
        repository.revision_lease(pinned["revision_id"]),
        repository._engine.connect() as guard,
    ):
        if not guard.execute(
            text("SELECT pg_try_advisory_lock(hashtextextended(:id,6))"),
            {"id": pinned["snapshot_id"]},
        ).scalar_one():
            raise ValueError("SNAPSHOT_EXPORT_ALREADY_RUNNING")
        guard.commit()
        try:
            current = (
                guard.execute(
                    text(
                        "SELECT * FROM delivery_snapshot_export WHERE snapshot_id=:id"
                    ),
                    {"id": pinned["snapshot_id"]},
                )
                .mappings()
                .one()
            )
            pinned = dict(current)
            guard.commit()
            if pinned["state"] == "COMPLETE":
                return {
                    "snapshot_id": pinned["snapshot_id"],
                    "state": "COMPLETE",
                    "exported_batches": 0,
                }
            with tempfile.TemporaryDirectory(
                prefix="zone-snapshot-", dir=service._work_root
            ) as temporary:
                path = Path(temporary) / "snapshot.gz"
                service._artifacts.materialize(manifest["normalized_object_key"], path)
                hasher = hashlib.sha256()
                with path.open("rb") as source:
                    for block in iter(lambda: source.read(1_048_576), b""):
                        hasher.update(block)
                if (
                    "sha256:" + hasher.hexdigest()
                    != manifest["normalized_artifact_digest"]
                ):
                    raise ValueError("SNAPSHOT_ARTIFACT_DIGEST_MISMATCH")
                opener = (
                    gzip.open
                    if manifest["normalized_artifact_encoding"] == "GZIP"
                    else open
                )
                exported = 0
                with opener(path, "rt", encoding="ascii") as stream:
                    previous, count, content = "", 0, hashlib.sha256()
                    index = 0
                    while True:
                        lines = list(itertools.islice(stream, batch_size))
                        if not lines and count:
                            break
                        records: list[dict[str, Any]] = []
                        for line in lines:
                            domain, separator, raw_nameservers = line.rstrip(
                                "\n"
                            ).partition("\t")
                            nameservers = raw_nameservers.split(",")
                            if (
                                not separator
                                or domain <= previous
                                or not domain.endswith("." + zone)
                                or sorted(set(nameservers)) != nameservers
                            ):
                                raise ValueError("SNAPSHOT_NORMALIZED_RECORD_INVALID")
                            records.append(
                                {"domain_name": domain, "nameservers": nameservers}
                            )
                            content.update(line.encode("ascii"))
                            previous, count = domain, count + 1
                        final = count == pinned["delegation_count"]
                        if count > pinned["delegation_count"]:
                            raise ValueError("SNAPSHOT_RECORD_COUNT_MISMATCH")
                        if final and (
                            stream.read(1)
                            or "sha256:" + content.hexdigest()
                            != pinned["revision_digest"]
                        ):
                            raise ValueError("SNAPSHOT_NORMALIZED_DIGEST_MISMATCH")
                        if index >= pinned["next_index"]:
                            if zone not in repository.active_granted_zones():
                                raise ValueError("SNAPSHOT_CZDS_GRANT_EXPIRED")
                            data = {
                                key: pinned[key]
                                for key in (
                                    "snapshot_id",
                                    "zone_name",
                                    "revision_id",
                                    "revision_digest",
                                    "delegation_count",
                                )
                            }
                            raw = event_bytes(
                                "DomainDelegationSnapshot",
                                {
                                    **data,
                                    "revision_recorded_at": pinned[
                                        "revision_recorded_at"
                                    ].isoformat(),
                                    "batch_index": index,
                                    "is_last_batch": final,
                                    "records": records,
                                    "records_digest": sha(
                                        json.dumps(
                                            records,
                                            sort_keys=True,
                                            separators=(",", ":"),
                                        ).encode()
                                    ),
                                    "previous_chunk_digest": pinned[
                                        "previous_chunk_digest"
                                    ],
                                    "baseline_only": True,
                                },
                                "zone-ingestion",
                                # The pinned revision clock belongs to the
                                # manifest, not the newly recorded chunk event.
                                stamp=datetime.now(UTC),
                            )
                            with repository._engine.begin() as connection:
                                journal.append_in(connection, SNAPSHOT_TOPIC, zone, raw)
                                pinned["previous_chunk_digest"] = sha(raw)
                                connection.execute(
                                    text(
                                        "UPDATE delivery_snapshot_export SET "
                                        "next_index=:idx,previous_chunk_digest=:digest,state=:state"
                                        " WHERE snapshot_id=:id"
                                    ),
                                    {
                                        "id": pinned["snapshot_id"],
                                        "idx": index + 1,
                                        "digest": sha(raw),
                                        "state": "COMPLETE" if final else "EXPORTING",
                                    },
                                )
                            exported += 1
                        index += 1
                        if final or (
                            max_batches is not None and exported >= max_batches
                        ):
                            return {
                                "snapshot_id": pinned["snapshot_id"],
                                "state": "COMPLETE" if final else "EXPORTING",
                                "exported_batches": exported,
                            }
                raise ValueError("SNAPSHOT_RECORD_COUNT_MISMATCH")
        finally:
            guard.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:id,6))"),
                {"id": pinned["snapshot_id"]},
            )
            guard.commit()
