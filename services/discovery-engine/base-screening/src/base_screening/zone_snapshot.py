# pyright: reportPrivateUsage=false
"""Verified current-zone baseline, separate from irrecoverable event history."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aelev_contracts.validation import validate_event
from aelev_delivery.journal import ZERO, sha, unpack
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    text,
)

if TYPE_CHECKING:
    from base_screening.repository import Repository


def tables_v1(metadata: MetaData) -> None:
    Table(
        "zone_snapshot_job",
        metadata,
        Column("snapshot_id", String(160), primary_key=True),
        Column("zone_name", String(253), nullable=False),
        Column("revision_id", String(160), nullable=False),
        Column("revision_digest", String(71), nullable=False),
        Column("revision_recorded_at", DateTime(timezone=True), nullable=False),
        Column("delegation_count", BigInteger, nullable=False),
        Column("state", String(32), nullable=False, server_default="RECEIVING"),
        Column("last_index", Integer, nullable=False, server_default="-1"),
        Column("final_index", Integer),
        Column("apply_index", Integer, nullable=False, server_default="0"),
        Column("cleanup_cursor", String(253), nullable=False, server_default=""),
    )
    Table(
        "zone_snapshot_chunk",
        metadata,
        Column("snapshot_id", String(160), primary_key=True),
        Column("batch_index", Integer, primary_key=True),
        Column("payload_digest", String(71), nullable=False),
        Column("payload", LargeBinary, nullable=False),
    )
    Table(
        "zone_revision_clock",
        metadata,
        Column("revision_id", String(160), primary_key=True),
        Column("recorded_at", DateTime(timezone=True), nullable=False),
    )
    Table(
        "zone_deferred_delta",
        metadata,
        Column("inbox_id", String(71), primary_key=True),
        Column("zone_name", String(253), nullable=False),
        Column("recorded_at", DateTime(timezone=True), nullable=False),
        Column("batch_index", Integer, nullable=False),
    )


class SnapshotReceiver:
    def __init__(self, repository: Repository) -> None:
        self.repository = repository
        self.engine = repository._engine

    def accept(self, raw: bytes) -> None:
        event = json.loads(raw)
        validate_event("DomainDelegationSnapshot", event)
        if event["source"] != "urn:aelev:zone-ingestion":
            raise ValueError("SNAPSHOT_INVALID_OWNER")
        data = event["data"]
        if (
            sha(
                json.dumps(
                    data["records"], sort_keys=True, separators=(",", ":")
                ).encode()
            )
            != data["records_digest"]
        ):
            raise ValueError("SNAPSHOT_RECORD_DIGEST_MISMATCH")
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,3))"),
                {"zone": data["zone_name"]},
            )
            connection.execute(
                text(
                    "\n                INSERT INTO "
                    "zone_snapshot_job(snapshot_id,zone_name,revision_id,revision_digest,"
                    "\n                   revision_recorded_at,delegation_count)"
                    "\n                VALUES "
                    "(:snapshot_id,:zone_name,:revision_id,:revision_digest,:revision_recorded_at,:delegation_count)"
                    "\n                ON CONFLICT DO NOTHING\n            "
                ),
                data,
            )
            job = (
                connection.execute(
                    text(
                        "SELECT * FROM zone_snapshot_job WHERE "
                        "snapshot_id=:snapshot_id FOR UPDATE"
                    ),
                    data,
                )
                .mappings()
                .one()
            )
            for field in (
                "zone_name",
                "revision_id",
                "revision_digest",
                "delegation_count",
            ):
                if job[field] != data[field]:
                    raise ValueError("SNAPSHOT_MANIFEST_CONFLICT")
            if job["revision_recorded_at"] != datetime.fromisoformat(
                data["revision_recorded_at"].replace("Z", "+00:00")
            ):
                raise ValueError("SNAPSHOT_MANIFEST_CONFLICT")
            prior = connection.execute(
                text(
                    "SELECT payload_digest FROM zone_snapshot_chunk WHERE "
                    "snapshot_id=:snapshot_id AND batch_index=:batch_index"
                ),
                data,
            ).scalar_one_or_none()
            if prior is not None:
                if prior != sha(raw):
                    raise ValueError("SNAPSHOT_CHUNK_ID_COLLISION")
                return
            if (
                data["batch_index"] != job["last_index"] + 1
                or job["final_index"] is not None
            ):
                raise ValueError("SNAPSHOT_CHUNK_SEQUENCE_GAP")
            previous = (
                ZERO
                if data["batch_index"] == 0
                else connection.execute(
                    text(
                        "SELECT payload_digest FROM zone_snapshot_chunk WHERE "
                        "snapshot_id=:snapshot_id AND batch_index=:previous"
                    ),
                    {**data, "previous": data["batch_index"] - 1},
                ).scalar_one()
            )
            if previous != data["previous_chunk_digest"]:
                raise ValueError("SNAPSHOT_CHAIN_MISMATCH")
            connection.execute(
                text(
                    "INSERT INTO "
                    "zone_snapshot_chunk(snapshot_id,batch_index,payload_digest,payload)"
                    " VALUES (:snapshot_id,:batch_index,:digest,:raw)"
                ),
                {**data, "digest": sha(raw), "raw": gzip.compress(raw, mtime=0)},
            )
            connection.execute(
                text("""
                UPDATE zone_snapshot_job SET last_index=:batch_index,
                   final_index=CASE WHEN :is_last_batch THEN :batch_index ELSE NULL END,
                   state=CASE WHEN :is_last_batch THEN 'VERIFYING' ELSE state END
                WHERE snapshot_id=:snapshot_id
            """),
                data,
            )
            connection.execute(
                text(
                    "INSERT INTO zone_revision_clock VALUES "
                    "(:revision_id,:revision_recorded_at) ON CONFLICT DO NOTHING"
                ),
                data,
            )

    def _chunk(self, snapshot: str, index: int) -> dict[str, Any]:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT payload,payload_digest FROM zone_snapshot_chunk "
                        "WHERE snapshot_id=:id AND batch_index=:idx"
                    ),
                    {"id": snapshot, "idx": index},
                )
                .mappings()
                .one()
            )
        raw = unpack(bytes(row["payload"]))
        if sha(raw) != row["payload_digest"]:
            raise ValueError("SNAPSHOT_STORED_CHUNK_CORRUPTION")
        return json.loads(raw)["data"]

    def work_once(self) -> bool:
        with self.engine.connect() as connection:
            job = (
                connection.execute(
                    text(
                        "SELECT * FROM zone_snapshot_job WHERE state IN "
                        "('VERIFYING','APPLYING','CLEANUP') ORDER BY "
                        "revision_recorded_at,snapshot_id LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
        if job is None:
            return self._deferred_once()
        snapshot = str(job["snapshot_id"])
        # Session lock fences verification, per-chunk apply and cleanup workers.
        with self.engine.connect() as guard:
            if not guard.execute(
                text("SELECT pg_try_advisory_lock(hashtextextended(:snapshot,4))"),
                {"snapshot": snapshot},
            ).scalar_one():
                return False
            guard.commit()
            try:
                # Another worker may have advanced the checkpoint between our
                # initial selection and acquiring the session fence.
                with self.engine.connect() as connection:
                    current = (
                        connection.execute(
                            text(
                                "SELECT * FROM zone_snapshot_job WHERE snapshot_id=:id"
                            ),
                            {"id": snapshot},
                        )
                        .mappings()
                        .one()
                    )
                    job = dict(current)
                if job["state"] not in {"VERIFYING", "APPLYING", "CLEANUP"}:
                    return False
                if job["state"] == "VERIFYING":
                    count, previous = 0, ""
                    digest = hashlib.sha256()
                    for index in range(int(job["final_index"]) + 1):
                        for record in self._chunk(snapshot, index)["records"]:
                            domain, nameservers = (
                                record["domain_name"],
                                record["nameservers"],
                            )
                            if (
                                domain <= previous
                                or not domain.endswith("." + job["zone_name"])
                                or not nameservers
                                or sorted(set(nameservers)) != nameservers
                            ):
                                raise ValueError("SNAPSHOT_NORMALIZED_RECORD_INVALID")
                            domain.encode("ascii")
                            digest.update(
                                (domain + "\t" + ",".join(nameservers) + "\n").encode(
                                    "ascii"
                                )
                            )
                            previous, count = domain, count + 1
                    valid = (
                        count == job["delegation_count"]
                        and "sha256:" + digest.hexdigest() == job["revision_digest"]
                    )
                    with self.engine.begin() as connection:
                        connection.execute(
                            text(
                                "UPDATE zone_snapshot_job SET state=:state WHERE "
                                "snapshot_id=:id"
                            ),
                            {
                                "id": snapshot,
                                "state": "APPLYING" if valid else "FAILED_INTEGRITY",
                            },
                        )
                    return True
                if job["state"] == "APPLYING":
                    self._apply_chunk(dict(job))
                    return True
                self._cleanup(dict(job))
                return True
            except (ValueError, UnicodeError):
                # Corrupt input is terminal and visible; never cycle endlessly
                # on it or apply an unverified current-zone baseline.
                with self.engine.begin() as connection:
                    connection.execute(
                        text(
                            "UPDATE zone_snapshot_job SET state='FAILED_INTEGRITY' "
                            "WHERE snapshot_id=:id"
                        ),
                        {"id": snapshot},
                    )
                return True
            finally:
                guard.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:snapshot,4))"),
                    {"snapshot": snapshot},
                )
                guard.commit()

    def _apply_chunk(self, job: dict[str, Any]) -> None:
        from base_screening.contracts import DeltaBatch, DeltaChange

        records = self._chunk(job["snapshot_id"], job["apply_index"])["records"]
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,3))"),
                {"zone": job["zone_name"]},
            )
            # Later deltas may precede the baseline in another topic. Never
            # replace a newer delegation or resurrect its removal.
            newer = set(
                connection.execute(
                    text("""
                SELECT d.domain_name FROM domain_delegation d JOIN zone_revision_clock c
                  ON c.revision_id=d.last_revision_id
                WHERE d.domain_name=ANY(:names) AND c.recorded_at>:stamp
            """),
                    {
                        "names": [r["domain_name"] for r in records],
                        "stamp": job["revision_recorded_at"],
                    },
                ).scalars()
            )
            changes = tuple(
                DeltaChange(r["domain_name"], "ADDED", tuple(r["nameservers"]))
                for r in records
                if r["domain_name"] not in newer
            )
            batch = DeltaBatch(
                inbox_id="",
                event_id="",
                event_source="urn:aelev:zone-ingestion",
                event_digest="",
                delta_batch_id=f"{job['snapshot_id']}:{job['apply_index']}",
                zone_name=job["zone_name"],
                revision_id=job["revision_id"],
                revision_digest=job["revision_digest"],
                previous_revision_id=None,
                previous_revision_digest=None,
                batch_index=job["apply_index"],
                is_last_batch=False,
                changes=changes,
                raw=b"",
            )
            self.repository._apply_changes(connection, batch)
            connection.execute(
                text("""
                UPDATE zone_snapshot_job SET apply_index=apply_index+1,
                  state=CASE WHEN apply_index=:final THEN 'CLEANUP' ELSE 'APPLYING' END
                WHERE snapshot_id=:id
            """),
                {"id": job["snapshot_id"], "final": job["final_index"]},
            )

    def _cleanup(self, job: dict[str, Any]) -> None:
        from base_screening.contracts import DeltaBatch, DeltaChange

        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,3))"),
                {"zone": job["zone_name"]},
            )
            rows = (
                connection.execute(
                    text(
                        "\n                SELECT d.domain_name FROM "
                        "domain_delegation d LEFT JOIN zone_revision_clock c"
                        "\n                  ON c.revision_id=d.last_revision_id"
                        "\n                WHERE d.zone_name=:zone AND d.active AND"
                        " d.last_revision_id<>:revision\n                  AND "
                        "d.domain_name>:cursor AND (c.recorded_at IS NULL OR "
                        "c.recorded_at<=:stamp)\n                ORDER BY "
                        "d.domain_name LIMIT 1000\n            "
                    ),
                    {
                        "zone": job["zone_name"],
                        "revision": job["revision_id"],
                        "cursor": job["cleanup_cursor"],
                        "stamp": job["revision_recorded_at"],
                    },
                )
                .scalars()
                .all()
            )
            changes = tuple(DeltaChange(str(name), "REMOVED", ()) for name in rows)
            batch = DeltaBatch(
                inbox_id="",
                event_id="",
                event_source="urn:aelev:zone-ingestion",
                event_digest="",
                delta_batch_id=job["snapshot_id"] + ":removed",
                zone_name=job["zone_name"],
                revision_id=job["revision_id"],
                revision_digest=job["revision_digest"],
                previous_revision_id=None,
                previous_revision_digest=None,
                batch_index=0,
                is_last_batch=False,
                changes=changes,
                raw=b"",
            )
            self.repository._apply_changes(connection, batch)
            connection.execute(
                text(
                    "UPDATE zone_snapshot_job SET "
                    "cleanup_cursor=:cursor,state=:state WHERE snapshot_id=:id"
                ),
                {
                    "id": job["snapshot_id"],
                    "cursor": str(rows[-1]) if rows else job["cleanup_cursor"],
                    "state": "CLEANUP" if rows else "COMPLETE",
                },
            )

    def _deferred_once(self) -> bool:
        from base_screening.contracts import (
            EXPECTED_TOPIC,
            KafkaCoordinate,
            parse_delta_batch,
        )

        with self.engine.begin() as connection:
            row = (
                connection.execute(
                    text(
                        "\n                SELECT d.*,i.payload FROM "
                        "zone_deferred_delta d JOIN inbox_event i USING(inbox_id)"
                        "\n                WHERE NOT EXISTS (SELECT 1 FROM "
                        "zone_snapshot_job j WHERE j.zone_name=d.zone_name"
                        "\n                   AND j.state NOT IN "
                        "('COMPLETE','FAILED_INTEGRITY'))\n                ORDER BY"
                        " d.recorded_at,d.batch_index LIMIT 1 FOR UPDATE OF d SKIP"
                        " LOCKED\n            "
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return False
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:zone,3))"),
                {"zone": row["zone_name"]},
            )
            raw = bytes(row["payload"])
            batch = parse_delta_batch(raw, KafkaCoordinate(EXPECTED_TOPIC, -1, -1))
            baseline = connection.execute(
                text(
                    "SELECT max(revision_recorded_at) FROM zone_snapshot_job WHERE "
                    "zone_name=:zone AND state='COMPLETE'"
                ),
                {"zone": row["zone_name"]},
            ).scalar_one_or_none()
            if baseline is None or row["recorded_at"] > baseline:
                self.repository._apply_changes(connection, batch)
            connection.execute(
                text("DELETE FROM zone_deferred_delta WHERE inbox_id=:id"),
                {"id": row["inbox_id"]},
            )
        return True
