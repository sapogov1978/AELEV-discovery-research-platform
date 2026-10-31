"""Transactional PostgreSQL repository and durable Kafka outbox."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from aelev_contracts.validation import validate_event
from aelev_runtime.process_control import ProcessController
from sqlalchemy import (
    Connection,
    Engine,
    func,
    insert,
    null,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from .catalog import CzdsGrantStatus, TldSnapshot
from .domain import DelegationDelta
from .processes import ROLES, reset_unfinished
from .schema import (
    czds_zone_availability,
    delegation_tombstone,
    operator_command,
    outbox_event,
    outbox_event_quarantine,
    temporary_zone_file_inbox,
    temporary_zone_file_quarantine,
    tld_catalog_snapshot,
    zone_access_grant,
    zone_acquisition_request,
    zone_catalog,
    zone_revision,
    zone_sync_run,
)
from .temporary_zone_contract import KafkaCoordinate, TemporaryZoneSubmission

_UNCOMMITTED_REVISION_STATES = (
    "SCHEDULED",
    "DOWNLOADING",
    "VERIFYING",
    "NORMALIZING",
    "PAUSED",
    "RETRY_WAIT",
)

_RUNNABLE_REVISION_STATES = (
    "SCHEDULED",
    "DOWNLOADING",
    "VERIFYING",
    "NORMALIZING",
    "COMMITTED",
    "DIFFING",
    "OUTBOX_READY",
)


class RevisionLeaseBusy(ValueError):
    """The exact revision already has an active executor."""


@dataclass(frozen=True, slots=True)
class Revision:
    revision_id: str
    zone_name: str
    provider_revision: str
    previous_revision_id: str | None
    state: str
    normalized_object_key: str | None
    normalized_digest: str | None
    normalized_artifact_digest: str | None
    normalized_artifact_encoding: str
    artifact_deleted_at: datetime | None
    delegation_count: int | None
    next_checkpoint: int
    desired_state: str
    resume_state: str | None
    started_at: datetime
    provider_acquired_at: datetime | None
    committed_at: datetime | None
    published_at: datetime | None
    download_expected_bytes: int | None = None
    downloaded_bytes: int = 0
    download_started_at: datetime | None = None
    transient_deleted_at: datetime | None = None
    transient_deleted_bytes: int | None = None
    transient_delete_reason: str | None = None
    source_kind: str = "ICANN_CZDS"


class ZoneRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.processes = ProcessController(engine, roles=ROLES, reset=reset_unfinished)

    def store_catalog(self, snapshot: TldSnapshot) -> None:
        now = datetime.now(UTC)
        snapshot_id = f"iana:{snapshot.revision}:{snapshot.digest}"
        with self._engine.begin() as connection:
            existing = connection.execute(
                select(tld_catalog_snapshot.c.iana_revision)
                .order_by(tld_catalog_snapshot.c.iana_revision.desc())
                .limit(1)
            ).scalar_one_or_none()
            if existing is not None and existing > snapshot.revision:
                raise ValueError("IANA catalogue cannot move backwards")
            known_snapshot = connection.execute(
                select(tld_catalog_snapshot.c.snapshot_id).where(
                    tld_catalog_snapshot.c.snapshot_id == snapshot_id
                )
            ).scalar_one_or_none()
            if known_snapshot is None:
                connection.execute(
                    insert(tld_catalog_snapshot).values(
                        snapshot_id=snapshot_id,
                        iana_revision=snapshot.revision,
                        content_digest=snapshot.digest,
                        entry_count=len(snapshot.entries),
                    )
                )
            connection.execute(
                update(zone_catalog).values(delegated=False, updated_at=now)
            )
            for entry in snapshot.entries:
                values = {
                    "zone_name": entry.zone_name,
                    "delegated": True,
                    "iana_revision": snapshot.revision,
                    "zone_type": entry.zone_type,
                    "manager_name": entry.manager_name,
                    "delegation_url": entry.delegation_url,
                    "catalog_refreshed_at": now,
                    "updated_at": now,
                }
                current = connection.execute(
                    select(zone_catalog.c.zone_name).where(
                        zone_catalog.c.zone_name == entry.zone_name
                    )
                ).scalar_one_or_none()
                if current is None:
                    connection.execute(insert(zone_catalog).values(**values))
                else:
                    connection.execute(
                        update(zone_catalog)
                        .where(zone_catalog.c.zone_name == entry.zone_name)
                        .values(**values)
                    )

    def record_czds_availability(self, entries: Mapping[str, str]) -> None:
        """Store the complete CZDS catalogue returned for this account."""
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(
                update(czds_zone_availability).values(
                    available=False,
                    last_checked_at=now,
                    updated_at=now,
                )
            )
            known_zones = set(
                connection.execute(
                    select(zone_catalog.c.zone_name).where(
                        zone_catalog.c.zone_name.in_(tuple(entries))
                    )
                ).scalars()
            )
            for zone_name in sorted(known_zones):
                current = connection.execute(
                    select(czds_zone_availability.c.zone_name).where(
                        czds_zone_availability.c.zone_name == zone_name
                    )
                ).scalar_one_or_none()
                values = {
                    "download_url": entries[zone_name],
                    "available": True,
                    "last_checked_at": now,
                    "last_seen_at": now,
                    "updated_at": now,
                }
                if current is None:
                    connection.execute(
                        insert(czds_zone_availability).values(
                            zone_name=zone_name,
                            first_seen_at=now,
                            **values,
                        )
                    )
                else:
                    connection.execute(
                        update(czds_zone_availability)
                        .where(czds_zone_availability.c.zone_name == zone_name)
                        .values(**values)
                    )

    def reconcile_czds_grants(self, statuses: Iterable[CzdsGrantStatus]) -> int:
        """Reconcile exact grant state from the authenticated ICANN account."""
        now = datetime.now(UTC)
        updated = 0
        with self._engine.begin() as connection:
            known_zones = set(
                connection.execute(select(zone_catalog.c.zone_name)).scalars()
            )
            for status in statuses:
                if status.zone_name not in known_zones:
                    continue
                current = (
                    connection.execute(
                        select(zone_access_grant).where(
                            zone_access_grant.c.zone_name == status.zone_name,
                            zone_access_grant.c.provider == "ICANN_CZDS",
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                approved = status.status.casefold() == "approved"
                if approved and status.expires_at is None:
                    raise ValueError(
                        f"approved CZDS request for {status.zone_name} has no expiry"
                    )
                state = "INACTIVE"
                if approved and status.expires_at is not None:
                    state = "ACTIVE" if status.expires_at > now else "EXPIRED"
                elif status.status.casefold() == "expired":
                    state = "EXPIRED"
                provider_values = {
                    "provider_request_id": status.request_id,
                    "provider_status": status.status,
                    "provider_auto_renew": status.auto_renew,
                    "provider_checked_at": now,
                    "state": state,
                    "updated_at": now,
                }
                if current is None:
                    if not approved or status.expires_at is None:
                        continue
                    if status.expires_at <= status.created_at:
                        raise ValueError(
                            f"CZDS request for {status.zone_name} has invalid dates"
                        )
                    connection.execute(
                        insert(zone_access_grant).values(
                            grant_id=f"czds:{status.zone_name}",
                            zone_name=status.zone_name,
                            provider="ICANN_CZDS",
                            valid_from=status.created_at,
                            expires_at=status.expires_at,
                            minimum_interval_seconds=86_400,
                            **provider_values,
                        )
                    )
                else:
                    values: dict[str, object] = dict(provider_values)
                    if approved and status.expires_at is not None:
                        values["expires_at"] = status.expires_at
                    connection.execute(
                        update(zone_access_grant)
                        .where(zone_access_grant.c.grant_id == current["grant_id"])
                        .values(**values)
                    )
                updated += 1
        return updated

    def start_sync_run(self, operation: str, *, scheduled_for: datetime) -> str:
        if operation not in {"IANA_CATALOGUE_SYNC", "CZDS_ACCESS_SYNC"}:
            raise ValueError("zone sync operation is invalid")
        if scheduled_for.tzinfo is None:
            raise ValueError("zone sync schedule requires an explicit timezone")
        now = datetime.now(UTC)
        run_id = "zone-sync-run:" + str(uuid.uuid4())
        with self._engine.begin() as connection:
            connection.execute(
                update(zone_sync_run)
                .where(
                    zone_sync_run.c.operation == operation,
                    zone_sync_run.c.state == "RUNNING",
                )
                .values(
                    state="FAILED",
                    completed_at=now,
                    error_code="WORKER_RESTARTED",
                    error_detail="Worker stopped before the operation completed.",
                )
            )
            connection.execute(
                insert(zone_sync_run).values(
                    run_id=run_id,
                    operation=operation,
                    state="RUNNING",
                    scheduled_for=scheduled_for,
                    started_at=now,
                )
            )
        return run_id

    def finish_sync_run(
        self,
        run_id: str,
        *,
        state: str,
        next_scheduled_at: datetime,
        result_count: int | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        if state not in {"SUCCEEDED", "FAILED"}:
            raise ValueError("zone sync terminal state is invalid")
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_sync_run)
                .where(
                    zone_sync_run.c.run_id == run_id,
                    zone_sync_run.c.state == "RUNNING",
                )
                .values(
                    state=state,
                    completed_at=datetime.now(UTC),
                    next_scheduled_at=next_scheduled_at,
                    result_count=result_count,
                    error_code=error_code,
                    error_detail=error_detail,
                )
            )
            if result.rowcount != 1:
                raise ValueError("zone sync run is not active")

    def list_sync_runs(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("zone sync run limit must be between 1 and 500")
        with self._engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(zone_sync_run)
                    .order_by(zone_sync_run.c.started_at.desc())
                    .limit(limit)
                ).mappings()
            ]

    def next_sync_scheduled_at(self, operation: str, *, default: datetime) -> datetime:
        if operation not in {"IANA_CATALOGUE_SYNC", "CZDS_ACCESS_SYNC"}:
            raise ValueError("zone sync operation is invalid")
        if default.tzinfo is None:
            raise ValueError("zone sync default requires an explicit timezone")
        with self._engine.connect() as connection:
            value = connection.execute(
                select(zone_sync_run.c.next_scheduled_at)
                .where(
                    zone_sync_run.c.operation == operation,
                    zone_sync_run.c.next_scheduled_at.is_not(None),
                )
                .order_by(zone_sync_run.c.started_at.desc())
                .limit(1)
            ).scalar_one_or_none()
        return _aware(value) if value is not None else default

    def czds_zone_is_available(self, zone_name: str) -> bool:
        with self._engine.connect() as connection:
            return bool(
                connection.execute(
                    select(czds_zone_availability.c.available).where(
                        czds_zone_availability.c.zone_name == zone_name
                    )
                ).scalar_one_or_none()
            )

    def czds_available_zone_count(self) -> int:
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    select(func.count())
                    .select_from(czds_zone_availability)
                    .where(czds_zone_availability.c.available.is_(True))
                ).scalar_one()
            )

    def list_zones(self, *, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            rows = [
                dict(row)
                for row in connection.execute(
                    select(zone_catalog)
                    .order_by(zone_catalog.c.zone_name)
                    .limit(limit)
                    .offset(offset)
                ).mappings()
            ]
            return self._enrich_zones(connection, rows)

    def zone(self, zone_name: str) -> dict[str, Any]:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(zone_catalog).where(zone_catalog.c.zone_name == zone_name)
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(zone_name)
            return self._enrich_zones(connection, [dict(row)])[0]

    def list_revisions(
        self, *, zone_name: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        statement = select(zone_revision)
        if zone_name is not None:
            statement = statement.where(zone_revision.c.zone_name == zone_name)
        with self._engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    statement.order_by(zone_revision.c.started_at.desc())
                    .limit(limit)
                    .offset(offset)
                ).mappings()
            ]

    def canonical_artifacts(self) -> list[dict[str, str]]:
        with self._engine.connect() as connection:
            return [
                {
                    "revision_id": str(row["revision_id"]),
                    "object_key": str(row["normalized_object_key"]),
                    "digest": str(row["normalized_digest"]),
                    "artifact_digest": str(row["normalized_artifact_digest"]),
                }
                for row in connection.execute(
                    select(
                        zone_revision.c.revision_id,
                        zone_revision.c.normalized_object_key,
                        zone_revision.c.normalized_digest,
                        zone_revision.c.normalized_artifact_digest,
                    )
                    .where(
                        zone_revision.c.state.in_(
                            ("COMMITTED", "DIFFING", "OUTBOX_READY", "PUBLISHED")
                        ),
                        zone_revision.c.normalized_object_key.is_not(None),
                        zone_revision.c.normalized_digest.is_not(None),
                        zone_revision.c.normalized_artifact_digest.is_not(None),
                        zone_revision.c.artifact_deleted_at.is_(None),
                    )
                    .order_by(zone_revision.c.started_at)
                ).mappings()
            ]

    def retirable_artifacts(self) -> list[dict[str, str]]:
        """Return retained artifacts superseded by a published revision."""
        with self._engine.connect() as connection:
            rows = connection.execute(text("""
                    SELECT older.revision_id, older.normalized_object_key
                    FROM zone_revision AS older
                    WHERE older.state = 'PUBLISHED'
                      AND older.normalized_object_key IS NOT NULL
                      AND older.artifact_deleted_at IS NULL
                      AND NOT EXISTS (SELECT 1 FROM delivery_snapshot_export e
                          WHERE e.revision_id=older.revision_id AND e.state='EXPORTING')
                      AND EXISTS (
                          SELECT 1 FROM zone_revision AS newer
                          WHERE newer.zone_name = older.zone_name
                            AND newer.state = 'PUBLISHED'
                            AND newer.committed_at > older.committed_at
                      )
                    ORDER BY older.zone_name, older.committed_at
                """)).mappings()
            return [
                {
                    "revision_id": str(row["revision_id"]),
                    "object_key": str(row["normalized_object_key"]),
                }
                for row in rows
            ]

    def mark_artifact_deleted(self, revision_id: str, *, object_key: str) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_revision)
                .where(
                    zone_revision.c.revision_id == revision_id,
                    zone_revision.c.normalized_object_key == object_key,
                    zone_revision.c.state == "PUBLISHED",
                )
                .values(artifact_deleted_at=datetime.now(UTC))
            )
            if result.rowcount != 1:
                raise ValueError("zone artifact retention state changed")

    def list_acquisition_requests(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(zone_acquisition_request)
                    .order_by(zone_acquisition_request.c.requested_at.desc())
                    .limit(limit)
                    .offset(offset)
                ).mappings()
            ]

    def revision_details(self, revision_id: str) -> dict[str, Any]:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(zone_revision).where(
                        zone_revision.c.revision_id == revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(revision_id)
            result = dict(row)
            result["delta_batch_count"] = connection.execute(
                select(func.count())
                .select_from(outbox_event)
                .where(outbox_event.c.revision_id == revision_id)
            ).scalar_one()
            return result

    @staticmethod
    def _enrich_zones(
        connection: Connection, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        names = [str(row["zone_name"]) for row in rows]
        if not names:
            return []
        grants = {
            str(row["zone_name"]): dict(row)
            for row in connection.execute(
                select(zone_access_grant).where(
                    zone_access_grant.c.zone_name.in_(names)
                )
            ).mappings()
        }
        availability = {
            str(row["zone_name"]): dict(row)
            for row in connection.execute(
                select(czds_zone_availability).where(
                    czds_zone_availability.c.zone_name.in_(names)
                )
            ).mappings()
        }
        latest: dict[str, dict[str, Any]] = {}
        current: dict[str, dict[str, Any]] = {}
        latest_temporary: dict[str, dict[str, Any]] = {}
        for revision_row in connection.execute(
            select(zone_revision)
            .where(zone_revision.c.zone_name.in_(names))
            .order_by(
                zone_revision.c.zone_name,
                zone_revision.c.started_at.desc(),
            )
        ).mappings():
            zone_name = str(revision_row["zone_name"])
            if revision_row["source_kind"] == "EXPERT_TEMPORARY":
                latest_temporary.setdefault(zone_name, dict(revision_row))
                continue
            latest.setdefault(zone_name, dict(revision_row))
            if revision_row["state"] == "PUBLISHED":
                current.setdefault(zone_name, dict(revision_row))
        now = datetime.now(UTC)
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            zone_name = str(row["zone_name"])
            grant = grants.get(zone_name)
            provider_access = availability.get(zone_name)
            revision = latest.get(zone_name)
            item["access_grant"] = grant
            item["czds_availability"] = provider_access
            item["latest_revision"] = revision
            item["current_revision"] = current.get(zone_name)
            item["latest_temporary_revision"] = latest_temporary.get(zone_name)
            next_acquisition: datetime | None = None
            if grant is not None and revision is not None:
                interval_origin = (
                    revision["provider_acquired_at"] or revision["started_at"]
                )
                next_acquisition = _aware(interval_origin) + timedelta(
                    seconds=int(grant["minimum_interval_seconds"])
                )
            item["next_acquisition_not_before"] = next_acquisition
            if not bool(row["delegated"]):
                reason = "NOT_IN_CURRENT_IANA_CATALOGUE"
            elif not bool(row["enabled"]):
                reason = "ZONE_DISABLED"
            elif (
                grant is None
                and provider_access is not None
                and provider_access["available"]
            ):
                reason = "CZDS_ACCESS_DISCOVERED_GRANT_METADATA_REQUIRED"
            elif grant is None:
                reason = "NO_ACTIVE_CZDS_GRANT"
            elif grant["state"] != "ACTIVE":
                reason = "CZDS_GRANT_INACTIVE"
            elif _aware(grant["valid_from"]) > now:
                reason = "CZDS_GRANT_NOT_YET_ACTIVE"
            elif _aware(grant["expires_at"]) <= now:
                reason = "CZDS_GRANT_EXPIRED"
            elif revision is not None and revision["state"] not in {
                "PUBLISHED",
                "FAILED",
                "CANCELLED",
                "EXPIRED",
            }:
                reason = "PREVIOUS_REVISION_NOT_PUBLISHED"
            elif next_acquisition is not None and next_acquisition > now:
                reason = "CZDS_MINIMUM_INTERVAL_ACTIVE"
            else:
                reason = None
            item["reason_code"] = reason
            item["summary"] = (
                "Зона готова к штатному получению"
                if reason is None
                else "Зона сейчас не будет получена"
            )
            result.append(item)
        return result

    def enabled_delegated_zones(self) -> set[str]:
        with self._engine.connect() as connection:
            return set(
                connection.execute(
                    select(zone_catalog.c.zone_name).where(
                        zone_catalog.c.enabled.is_(True),
                        zone_catalog.c.delegated.is_(True),
                    )
                ).scalars()
            )

    def set_zone_enabled(self, zone_name: str, enabled: bool) -> None:
        with self._engine.begin() as connection:
            self._set_zone_enabled(connection, zone_name, enabled)

    def command_set_zone_enabled(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        zone_name: str,
        enabled: bool,
    ) -> dict[str, object]:
        """Atomically audit and apply an idempotent operator zone command."""
        action = "ENABLE" if enabled else "DISABLE"

        def mutate(connection: Connection) -> dict[str, object]:
            self._set_zone_enabled(connection, zone_name, enabled)
            return {
                "zone_name": zone_name,
                "enabled": enabled,
                "summary": "Зона включена" if enabled else "Зона выключена",
                "consequence": (
                    "Следующие разрешённые ревизии будут обрабатываться"
                    if enabled
                    else "Новые ревизии не планируются; история сохранена"
                ),
            }

        return self._record_mutation(
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            action=action,
            zone_name=zone_name,
            request={"action": action},
            mutate=mutate,
        )

    def put_grant(
        self,
        *,
        zone_name: str,
        expires_at: datetime,
        minimum_interval_seconds: int,
        valid_from: datetime | None = None,
    ) -> str:
        if minimum_interval_seconds < 86_400:
            raise ValueError("CZDS interval cannot be shorter than 24 hours")
        start = valid_from or datetime.now(UTC)
        with self._engine.begin() as connection:
            return self._put_grant(
                connection,
                zone_name=zone_name,
                expires_at=expires_at,
                minimum_interval_seconds=minimum_interval_seconds,
                valid_from=start,
            )

    def command_put_grant(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        zone_name: str,
        expires_at: datetime,
        minimum_interval_seconds: int,
    ) -> dict[str, object]:
        """Atomically audit and apply an idempotent CZDS grant command."""
        request: dict[str, object] = {
            "expires_at": expires_at.isoformat(),
            "minimum_interval_seconds": minimum_interval_seconds,
        }

        def mutate(connection: Connection) -> dict[str, object]:
            grant_id = self._put_grant(
                connection,
                zone_name=zone_name,
                expires_at=expires_at,
                minimum_interval_seconds=minimum_interval_seconds,
                valid_from=datetime.now(UTC),
            )
            return {
                "grant_id": grant_id,
                "zone_name": zone_name,
                "expires_at": expires_at.isoformat(),
                "minimum_interval_seconds": minimum_interval_seconds,
                "summary": "Разрешение CZDS сохранено",
            }

        return self._record_mutation(
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            action="UPSERT_GRANT",
            zone_name=zone_name,
            request=request,
            mutate=mutate,
        )

    def active_granted_zones(self, now: datetime | None = None) -> set[str]:
        moment = now or datetime.now(UTC)
        with self._engine.connect() as connection:
            return set(
                connection.execute(
                    select(zone_access_grant.c.zone_name)
                    .join(zone_catalog)
                    .where(
                        zone_access_grant.c.state == "ACTIVE",
                        zone_access_grant.c.valid_from <= moment,
                        zone_access_grant.c.expires_at > moment,
                        zone_catalog.c.enabled.is_(True),
                        zone_catalog.c.delegated.is_(True),
                    )
                ).scalars()
            )

    def record_access_verification(
        self, checked_zones: set[str], available_zones: set[str]
    ) -> None:
        if not checked_zones:
            return
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            for zone_name in checked_zones:
                connection.execute(
                    update(zone_access_grant)
                    .where(zone_access_grant.c.zone_name == zone_name)
                    .values(
                        last_verified_at=now,
                        last_verification_status=(
                            "AVAILABLE"
                            if zone_name in available_zones
                            else "NOT_RETURNED"
                        ),
                        updated_at=now,
                    )
                )

    def command_request_acquisition(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        zone_name: str,
        request_kind: str,
        operator_comment: str | None,
    ) -> dict[str, object]:
        if request_kind not in {"ACQUIRE", "REFRESH_ACCESS"}:
            raise ValueError("unsupported zone request kind")

        def mutate(connection: Connection) -> dict[str, object]:
            self._assert_zone_request_allowed(
                connection,
                zone_name=zone_name,
                require_interval=request_kind == "ACQUIRE",
            )
            existing = (
                connection.execute(
                    select(zone_acquisition_request).where(
                        zone_acquisition_request.c.zone_name == zone_name,
                        zone_acquisition_request.c.request_kind == request_kind,
                        zone_acquisition_request.c.state.in_(("REQUESTED", "CLAIMED")),
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                request_id = str(existing["request_id"])
            else:
                request_id = str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"zone-request:{request_kind}:{idempotency_key}",
                    )
                )
                connection.execute(
                    insert(zone_acquisition_request).values(
                        request_id=request_id,
                        zone_name=zone_name,
                        request_kind=request_kind,
                        state="REQUESTED",
                        requested_by=actor_id,
                        operator_comment=operator_comment,
                    )
                )
            return {
                "request_id": request_id,
                "zone_name": zone_name,
                "request_kind": request_kind,
                "state": "REQUESTED",
                "summary": (
                    "Получение зоны поставлено в очередь"
                    if request_kind == "ACQUIRE"
                    else "Проверка разрешения поставлена в очередь"
                ),
                "consequence": "Worker выполнит команду без обхода ограничений CZDS",
            }

        return self._record_mutation(
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            action=request_kind,
            zone_name=zone_name,
            request={"kind": request_kind, "comment": operator_comment},
            mutate=mutate,
        )

    @staticmethod
    def _assert_zone_request_allowed(
        connection: Connection, *, zone_name: str, require_interval: bool
    ) -> None:
        now = datetime.now(UTC)
        zone = (
            connection.execute(
                select(zone_catalog).where(zone_catalog.c.zone_name == zone_name)
            )
            .mappings()
            .one_or_none()
        )
        if zone is None or not zone["delegated"]:
            raise ValueError("zone is absent from current IANA catalogue")
        if not zone["enabled"]:
            raise ValueError("zone is disabled")
        if not require_interval:
            return
        grant = (
            connection.execute(
                select(zone_access_grant).where(
                    zone_access_grant.c.zone_name == zone_name,
                    zone_access_grant.c.provider == "ICANN_CZDS",
                )
            )
            .mappings()
            .one_or_none()
        )
        if grant is None:
            raise ValueError("zone has no CZDS grant")
        if (
            grant["state"] != "ACTIVE"
            or _aware(grant["valid_from"]) > now
            or _aware(grant["expires_at"]) <= now
        ):
            raise ValueError("zone has no active CZDS grant")
        latest = (
            connection.execute(
                select(zone_revision)
                .where(zone_revision.c.zone_name == zone_name)
                .order_by(zone_revision.c.started_at.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        if latest is None:
            return
        if latest["desired_state"] != "RUNNING":
            raise ValueError("previous zone revision is paused")
        if latest["state"] in _UNCOMMITTED_REVISION_STATES:
            raise ValueError("previous zone revision is not committed")
        origin = latest["provider_acquired_at"] or latest["started_at"]
        elapsed = (now - _aware(origin)).total_seconds()
        if elapsed < int(grant["minimum_interval_seconds"]):
            raise ValueError("CZDS minimum acquisition interval has not elapsed")

    def claim_acquisition_requests(
        self, *, limit: int = 1, lease_seconds: int = 600, worker_id: str = "legacy"
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        expired = now - timedelta(seconds=lease_seconds)
        with self._engine.begin() as connection:
            rows = list(
                connection.execute(
                    select(zone_acquisition_request)
                    .where(
                        (zone_acquisition_request.c.state == "REQUESTED")
                        | (
                            (zone_acquisition_request.c.state == "CLAIMED")
                            & (
                                (zone_acquisition_request.c.lease_until <= now)
                                | (
                                    zone_acquisition_request.c.lease_until.is_(None)
                                    & (zone_acquisition_request.c.claimed_at < expired)
                                )
                            )
                        )
                    )
                    .where(zone_acquisition_request.c.available_at <= now)
                    .order_by(
                        zone_acquisition_request.c.requested_at,
                        zone_acquisition_request.c.request_id,
                    )
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                ).mappings()
            )
            claimed: list[dict[str, Any]] = []
            for row in rows:
                connection.execute(
                    update(zone_acquisition_request)
                    .where(zone_acquisition_request.c.request_id == row["request_id"])
                    .values(
                        state="CLAIMED",
                        claimed_at=now,
                        lease_owner=worker_id,
                        lease_generation=row["lease_generation"] + 1,
                        lease_until=now + timedelta(seconds=lease_seconds),
                        attempt_count=row["attempt_count"] + 1,
                    )
                )
                claimed.append(
                    dict(row)
                    | {
                        "lease_owner": worker_id,
                        "lease_generation": row["lease_generation"] + 1,
                        "attempt_count": row["attempt_count"] + 1,
                    }
                )
            return claimed

    def renew_acquisition_request(
        self,
        request_id: str,
        *,
        worker_id: str,
        generation: int,
        lease_seconds: int = 600,
    ) -> bool:
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            connection.execute(text("SET LOCAL lock_timeout = '2s'"))
            result = connection.execute(
                update(zone_acquisition_request)
                .where(
                    zone_acquisition_request.c.request_id == request_id,
                    zone_acquisition_request.c.state == "CLAIMED",
                    zone_acquisition_request.c.lease_owner == worker_id,
                    zone_acquisition_request.c.lease_generation == generation,
                    zone_acquisition_request.c.lease_until > now,
                )
                .values(
                    claimed_at=now, lease_until=now + timedelta(seconds=lease_seconds)
                )
            )
            return result.rowcount == 1

    def retry_acquisition_request(
        self,
        request_id: str,
        *,
        worker_id: str,
        generation: int,
        available_at: datetime,
        result_code: str,
    ) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_acquisition_request)
                .where(
                    zone_acquisition_request.c.request_id == request_id,
                    zone_acquisition_request.c.state == "CLAIMED",
                    zone_acquisition_request.c.lease_owner == worker_id,
                    zone_acquisition_request.c.lease_generation == generation,
                    zone_acquisition_request.c.lease_until > datetime.now(UTC),
                )
                .values(
                    state="REQUESTED",
                    available_at=available_at,
                    lease_owner=None,
                    lease_until=None,
                    result_code=result_code,
                )
            )
            if result.rowcount != 1:
                raise ValueError("zone acquisition request lease lost")

    def enqueue_available_zones(self) -> int:
        """Queue account catalogue zones without probing or downloading any file."""
        now = datetime.now(UTC)
        queued = 0
        allowed = self.active_granted_zones() & self.enabled_delegated_zones()
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtextextended('zone-job-scheduler', 0))"
                )
            )
            zones = (
                connection.execute(
                    select(czds_zone_availability.c.zone_name).where(
                        czds_zone_availability.c.available.is_(True),
                        czds_zone_availability.c.zone_name.in_(allowed),
                    )
                )
                .scalars()
                .all()
            )
            for zone_name in zones:
                pending = connection.execute(
                    select(zone_acquisition_request.c.request_id)
                    .where(
                        zone_acquisition_request.c.zone_name == zone_name,
                        zone_acquisition_request.c.state.in_(("REQUESTED", "CLAIMED")),
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if pending:
                    continue
                latest = (
                    connection.execute(
                        select(zone_revision.c.state, zone_revision.c.desired_state)
                        .where(zone_revision.c.zone_name == zone_name)
                        .order_by(zone_revision.c.started_at.desc())
                        .limit(1)
                    )
                    .mappings()
                    .first()
                )
                if latest and (
                    latest["desired_state"] != "RUNNING"
                    and latest["state"] not in {"CANCELLED", "EXPIRED"}
                ):
                    continue
                if latest is None or latest["state"] in {
                    "OUTBOX_READY",
                    "PUBLISHED",
                    "FAILED",
                    "CANCELLED",
                    "EXPIRED",
                }:
                    interval = self.zone(zone_name).get("next_acquisition_not_before")
                    if isinstance(interval, datetime) and interval > now:
                        continue
                connection.execute(
                    insert(zone_acquisition_request).values(
                        request_id=str(uuid.uuid4()),
                        zone_name=zone_name,
                        request_kind="ACQUIRE",
                        state="REQUESTED",
                        requested_by="SYSTEM",
                        requested_at=now,
                        available_at=now,
                    )
                )
                queued += 1
        return queued

    def acquisition_url(self, zone_name: str) -> str | None:
        with self._engine.connect() as connection:
            return connection.execute(
                select(czds_zone_availability.c.download_url).where(
                    czds_zone_availability.c.zone_name == zone_name,
                    czds_zone_availability.c.available.is_(True),
                )
            ).scalar_one_or_none()

    def has_runnable_revision(self) -> bool:
        """Return whether a worker must resume durable unfinished work."""
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(zone_revision.c.revision_id)
                    .where(
                        zone_revision.c.state.in_(_RUNNABLE_REVISION_STATES),
                        zone_revision.c.desired_state == "RUNNING",
                    )
                    .limit(1)
                ).scalar_one_or_none()
                is not None
            )

    def provider_revision_is_published(
        self, zone_name: str, provider_revision: str
    ) -> bool:
        """Return whether exact provider bytes were already fully published."""
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(zone_revision.c.revision_id)
                    .where(
                        zone_revision.c.zone_name == zone_name,
                        zone_revision.c.provider_revision == provider_revision,
                        zone_revision.c.source_kind == "ICANN_CZDS",
                        zone_revision.c.state == "PUBLISHED",
                    )
                    .limit(1)
                ).scalar_one_or_none()
                is not None
            )

    def provider_revision_state(
        self, zone_name: str, provider_revision: str
    ) -> str | None:
        """Return the latest local state for exact provider bytes."""
        with self._engine.connect() as connection:
            return connection.execute(
                select(zone_revision.c.state)
                .where(
                    zone_revision.c.zone_name == zone_name,
                    zone_revision.c.provider_revision == provider_revision,
                    zone_revision.c.source_kind == "ICANN_CZDS",
                )
                .order_by(zone_revision.c.started_at.desc())
                .limit(1)
            ).scalar_one_or_none()

    def finish_acquisition_request(
        self,
        request_id: str,
        *,
        state: str,
        result_code: str,
        revision_id: str | None = None,
        result_detail: str | None = None,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> None:
        if state not in {"COMPLETED", "FAILED"}:
            raise ValueError("invalid acquisition request terminal state")
        with self._engine.begin() as connection:
            guard = (
                ()
                if worker_id is None
                else (
                    zone_acquisition_request.c.lease_owner == worker_id,
                    zone_acquisition_request.c.lease_generation == generation,
                    zone_acquisition_request.c.lease_until > datetime.now(UTC),
                )
            )
            result = connection.execute(
                update(zone_acquisition_request)
                .where(
                    zone_acquisition_request.c.request_id == request_id,
                    zone_acquisition_request.c.state == "CLAIMED",
                    *guard,
                )
                .values(
                    state=state,
                    result_code=result_code,
                    revision_id=revision_id,
                    result_detail=result_detail,
                    completed_at=datetime.now(UTC),
                    lease_owner=None,
                    lease_until=None,
                )
            )
            if result.rowcount != 1:
                raise ValueError("acquisition request lease is no longer active")

    def command_control_revision(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        revision_id: str,
        action: str,
        reason: str | None,
    ) -> dict[str, object]:
        if action not in {"PAUSE", "RESUME", "CANCEL"}:
            raise ValueError("unsupported run control action")
        if action == "CANCEL" and not reason:
            raise ValueError("cancellation reason is required")

        def mutate(connection: Connection) -> dict[str, object]:
            row = (
                connection.execute(
                    select(zone_revision).where(
                        zone_revision.c.revision_id == revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError("zone operation was not found")
            current = str(row["state"])
            now = datetime.now(UTC)
            if action == "PAUSE":
                allowed = {
                    "SCHEDULED",
                    "DOWNLOADING",
                    "NORMALIZING",
                    "COMMITTED",
                    "DIFFING",
                    "OUTBOX_READY",
                }
                if current not in allowed:
                    raise ValueError(
                        "zone operation cannot be paused in its current state"
                    )
                values: dict[str, object] = {
                    "desired_state": "PAUSED",
                    "control_reason": reason,
                    "control_actor": actor_id,
                    "control_updated_at": now,
                    "updated_at": now,
                }
                if current in {"SCHEDULED", "OUTBOX_READY"}:
                    values.update(state="PAUSED", resume_state=current)
                summary = "Пауза запрошена"
            elif action == "RESUME":
                if current != "PAUSED" or not row["resume_state"]:
                    raise ValueError("zone operation is not paused")
                values = {
                    "state": row["resume_state"],
                    "desired_state": "RUNNING",
                    "resume_state": None,
                    "control_reason": reason,
                    "control_actor": actor_id,
                    "control_updated_at": now,
                    "updated_at": now,
                }
                summary = "Продолжение разрешено"
            else:
                if current not in {"SCHEDULED", "DOWNLOADING", "NORMALIZING"}:
                    raise ValueError(
                        "committed or partially published revision cannot be cancelled"
                    )
                values = {
                    "desired_state": "CANCELLED",
                    "control_reason": reason,
                    "control_actor": actor_id,
                    "control_updated_at": now,
                    "updated_at": now,
                }
                if current == "SCHEDULED":
                    values.update(state="CANCELLED", resume_state="SCHEDULED")
                summary = "Отмена запрошена"
            connection.execute(
                update(zone_revision)
                .where(zone_revision.c.revision_id == revision_id)
                .values(**values)
            )
            return {
                "run_id": revision_id,
                "action": action,
                "summary": summary,
                "consequence": "Worker применит команду в ближайшей безопасной точке",
            }

        return self._record_mutation(
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            action=action,
            zone_name=None,
            request={"run_id": revision_id, "action": action, "reason": reason},
            mutate=mutate,
        )

    def checkpoint_run_control(self, revision_id: str, phase: str) -> str:
        with self._engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            connection.execute(text("SET LOCAL lock_timeout = '2s'"))
            desired = connection.execute(
                select(zone_revision.c.desired_state).where(
                    zone_revision.c.revision_id == revision_id
                )
            ).scalar_one()
            if desired not in {"PAUSED", "CANCELLED"}:
                return "RUNNING"
            connection.execute(
                update(zone_revision)
                .where(zone_revision.c.revision_id == revision_id)
                .values(
                    state=desired,
                    resume_state=phase,
                    updated_at=datetime.now(UTC),
                )
            )
            return str(desired)

    def metrics_snapshot(self) -> dict[str, Any]:
        latest_processed = (
            select(
                zone_revision.c.zone_name,
                zone_revision.c.delegation_count,
                zone_revision.c.committed_at,
                func.row_number()
                .over(
                    partition_by=zone_revision.c.zone_name,
                    order_by=zone_revision.c.started_at.desc(),
                )
                .label("position"),
            )
            .where(
                zone_revision.c.delegation_count.is_not(None),
                zone_revision.c.source_kind == "ICANN_CZDS",
            )
            .subquery()
        )
        now = datetime.now(UTC)
        with self._engine.connect() as connection:
            revision_states = {
                str(state): int(count)
                for state, count in connection.execute(
                    select(zone_revision.c.state, func.count())
                    .group_by(zone_revision.c.state)
                    .order_by(zone_revision.c.state)
                )
            }
            processed = (
                connection.execute(
                    select(
                        func.count().label("zones"),
                        func.coalesce(
                            func.sum(latest_processed.c.delegation_count), 0
                        ).label("delegations"),
                        func.max(latest_processed.c.committed_at).label(
                            "last_processed_at"
                        ),
                    ).where(latest_processed.c.position == 1)
                )
                .mappings()
                .one()
            )
            changes = (
                connection.execute(
                    select(
                        func.coalesce(
                            func.sum(zone_revision.c.added_delta_count), 0
                        ).label("ADDED"),
                        func.coalesce(
                            func.sum(zone_revision.c.removed_delta_count), 0
                        ).label("REMOVED"),
                        func.coalesce(
                            func.sum(zone_revision.c.nameservers_changed_delta_count),
                            0,
                        ).label("NAMESERVERS_CHANGED"),
                        func.coalesce(
                            func.sum(zone_revision.c.reintroduced_delta_count), 0
                        ).label("REINTRODUCED"),
                    )
                )
                .mappings()
                .one()
            )
            oldest_pending = connection.execute(
                select(func.min(outbox_event.c.created_at)).where(
                    outbox_event.c.published_at.is_(None)
                )
            ).scalar_one_or_none()

            def timestamp(value: datetime | None) -> float:
                return 0.0 if value is None else _aware(value).timestamp()

            return {
                "catalog_zones": connection.execute(
                    select(func.count()).select_from(zone_catalog)
                ).scalar_one(),
                "enabled_zones": connection.execute(
                    select(func.count())
                    .select_from(zone_catalog)
                    .where(zone_catalog.c.enabled.is_(True))
                ).scalar_one(),
                "active_grants": len(self.active_granted_zones()),
                "processed_zones": int(processed["zones"]),
                "authoritative_delegations": int(processed["delegations"]),
                "last_processed_timestamp_seconds": timestamp(
                    processed["last_processed_at"]
                ),
                "last_published_timestamp_seconds": timestamp(
                    connection.execute(
                        select(func.max(zone_revision.c.published_at))
                    ).scalar_one_or_none()
                ),
                "pending_outbox": connection.execute(
                    select(func.count())
                    .select_from(outbox_event)
                    .where(outbox_event.c.published_at.is_(None))
                ).scalar_one(),
                "outbox_oldest_age_seconds": (
                    0.0
                    if oldest_pending is None
                    else max(0.0, (now - _aware(oldest_pending)).total_seconds())
                ),
                "delegation_changes": {
                    change_type: int(changes[change_type])
                    for change_type in (
                        "ADDED",
                        "REMOVED",
                        "NAMESERVERS_CHANGED",
                        "REINTRODUCED",
                    )
                },
                "revision_states": revision_states,
            }

    def publication_statistics(self) -> dict[str, object]:
        """Return exact owner-local Kafka publication counters."""
        latest_published = (
            select(
                zone_revision.c.zone_name,
                zone_revision.c.delegation_count,
                func.row_number()
                .over(
                    partition_by=zone_revision.c.zone_name,
                    order_by=(
                        zone_revision.c.published_at.desc(),
                        zone_revision.c.started_at.desc(),
                    ),
                )
                .label("position"),
            )
            .where(
                zone_revision.c.published_at.is_not(None),
                zone_revision.c.delegation_count.is_not(None),
                zone_revision.c.source_kind == "ICANN_CZDS",
            )
            .subquery()
        )
        prepared_records = select(
            func.coalesce(
                func.sum(
                    zone_revision.c.added_delta_count
                    + zone_revision.c.removed_delta_count
                    + zone_revision.c.nameservers_changed_delta_count
                    + zone_revision.c.reintroduced_delta_count
                ),
                0,
            )
        ).scalar_subquery()
        awaiting_records = (
            select(
                func.coalesce(
                    func.sum(
                        func.json_array_length(
                            outbox_event.c.payload["data"]["changes"]
                        )
                    ),
                    0,
                )
            )
            .where(
                outbox_event.c.topic == "discovery.domain-delegation-deltas.v1",
                outbox_event.c.published_at.is_(None),
            )
            .scalar_subquery()
        )
        with self._engine.connect() as connection:
            published_domains = (
                connection.execute(
                    select(
                        func.count().label("zones"),
                        func.coalesce(
                            func.sum(latest_published.c.delegation_count), 0
                        ).label("domains"),
                    ).where(latest_published.c.position == 1)
                )
                .mappings()
                .one()
            )
            row = (
                connection.execute(
                    select(
                        prepared_records.label("prepared_records"),
                        awaiting_records.label("awaiting_records"),
                        func.count(outbox_event.c.event_id)
                        .filter(
                            outbox_event.c.topic
                            == "discovery.domain-delegation-deltas.v1",
                            outbox_event.c.published_at.is_not(None),
                        )
                        .label("published_batches"),
                        func.count(outbox_event.c.event_id)
                        .filter(
                            outbox_event.c.topic
                            == "discovery.domain-delegation-deltas.v1",
                            outbox_event.c.published_at.is_(None),
                        )
                        .label("awaiting_batches"),
                    ).select_from(outbox_event)
                )
                .mappings()
                .one()
            )
        prepared = int(row["prepared_records"])
        awaiting = int(row["awaiting_records"])
        if awaiting > prepared:
            raise ValueError("outbox record count exceeds prepared revision records")
        return {
            "owner": "zone-ingestion",
            "topic": "discovery.domain-delegation-deltas.v1",
            "published_domains": int(published_domains["domains"]),
            "published_zones": int(published_domains["zones"]),
            "published_records": prepared - awaiting,
            "awaiting_publication_records": awaiting,
            "published_batches": int(row["published_batches"]),
            "awaiting_publication_batches": int(row["awaiting_batches"]),
            "measured_at": datetime.now(UTC).isoformat(),
        }

    def state_events(
        self, *, after: datetime, limit: int = 500
    ) -> list[dict[str, Any]]:
        with self._engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            events: list[dict[str, Any]] = []
            for row in connection.execute(
                select(zone_revision)
                .where(zone_revision.c.updated_at > after)
                .limit(limit)
            ).mappings():
                item = dict(row)
                events.append(
                    {
                        "kind": "REVISION",
                        "recorded_at": item["updated_at"],
                        "resource_id": item["revision_id"],
                        "zone_name": item["zone_name"],
                        "state": item["state"],
                        "desired_state": item["desired_state"],
                    }
                )
            for row in connection.execute(
                select(zone_access_grant)
                .where(zone_access_grant.c.updated_at > after)
                .limit(limit)
            ).mappings():
                item = dict(row)
                events.append(
                    {
                        "kind": "ACCESS_GRANT",
                        "recorded_at": item["updated_at"],
                        "resource_id": item["grant_id"],
                        "zone_name": item["zone_name"],
                        "state": item["state"],
                        "verification_status": item["last_verification_status"],
                    }
                )
            sync_event_time = func.coalesce(
                zone_sync_run.c.completed_at,
                zone_sync_run.c.started_at,
            )
            for row in connection.execute(
                select(zone_sync_run, sync_event_time.label("event_time"))
                .where(sync_event_time > after)
                .limit(limit)
            ).mappings():
                item = dict(row)
                events.append(
                    {
                        "kind": "SYNC_RUN",
                        "recorded_at": item["event_time"],
                        "resource_id": item["run_id"],
                        "operation": item["operation"],
                        "state": item["state"],
                        "error_code": item["error_code"],
                    }
                )
            request_time = func.coalesce(
                zone_acquisition_request.c.completed_at,
                zone_acquisition_request.c.claimed_at,
                zone_acquisition_request.c.requested_at,
            )
            for row in connection.execute(
                select(zone_acquisition_request, request_time.label("event_time"))
                .where(request_time > after)
                .limit(limit)
            ).mappings():
                item = dict(row)
                events.append(
                    {
                        "kind": "ACQUISITION_REQUEST",
                        "recorded_at": item["event_time"],
                        "resource_id": item["request_id"],
                        "zone_name": item["zone_name"],
                        "state": item["state"],
                        "result_code": item["result_code"],
                    }
                )
        return sorted(events, key=lambda item: item["recorded_at"])[:limit]

    def schedule_revision(self, zone_name: str, provider_revision: str) -> Revision:
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:zone, 0))"),
                {"zone": zone_name},
            )
            attempts = list(
                connection.execute(
                    select(zone_revision)
                    .where(
                        zone_revision.c.zone_name == zone_name,
                        zone_revision.c.provider_revision == provider_revision,
                        zone_revision.c.source_kind == "ICANN_CZDS",
                    )
                    .order_by(zone_revision.c.started_at.desc())
                ).mappings()
            )
            reusable = next(
                (
                    attempt
                    for attempt in attempts
                    if attempt["state"] not in {"CANCELLED", "EXPIRED"}
                ),
                None,
            )
            if reusable is not None:
                return _revision(reusable)
            grant = (
                connection.execute(
                    select(zone_access_grant).where(
                        zone_access_grant.c.zone_name == zone_name,
                        zone_access_grant.c.provider == "ICANN_CZDS",
                        zone_access_grant.c.state == "ACTIVE",
                        zone_access_grant.c.valid_from <= now,
                        zone_access_grant.c.expires_at > now,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if grant is None:
                raise ValueError("zone has no active CZDS grant")
            active = connection.execute(
                select(zone_revision.c.revision_id).where(
                    zone_revision.c.zone_name == zone_name,
                    zone_revision.c.state.in_(_UNCOMMITTED_REVISION_STATES),
                )
            ).scalar_one_or_none()
            if active is not None:
                raise ValueError("previous zone revision is not committed")
            latest = (
                connection.execute(
                    select(zone_revision)
                    .where(
                        zone_revision.c.zone_name == zone_name,
                        zone_revision.c.source_kind == "ICANN_CZDS",
                    )
                    .order_by(zone_revision.c.started_at.desc())
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )
            if latest is not None:
                interval_origin = latest["provider_acquired_at"] or latest["started_at"]
                elapsed = (now - _aware(interval_origin)).total_seconds()
                if elapsed < grant["minimum_interval_seconds"]:
                    raise ValueError(
                        "CZDS minimum acquisition interval has not elapsed"
                    )
            attempt_number = len(attempts) + 1
            identity = f"czds:{zone_name}:{provider_revision}"
            if attempt_number > 1:
                identity = f"{identity}:attempt:{attempt_number}"
            revision_id = "zone-revision:" + str(
                uuid.uuid5(uuid.NAMESPACE_URL, identity)
            )
            previous = connection.execute(
                select(zone_revision.c.revision_id)
                .where(
                    zone_revision.c.zone_name == zone_name,
                    zone_revision.c.committed_at.is_not(None),
                    zone_revision.c.normalized_object_key.is_not(None),
                    zone_revision.c.artifact_deleted_at.is_(None),
                )
                .order_by(zone_revision.c.committed_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            connection.execute(
                insert(zone_revision).values(
                    revision_id=revision_id,
                    zone_name=zone_name,
                    provider_revision=provider_revision,
                    source_kind="ICANN_CZDS",
                    previous_revision_id=previous,
                    state="SCHEDULED",
                    started_at=now,
                    updated_at=now,
                )
            )
            row = (
                connection.execute(
                    select(zone_revision).where(
                        zone_revision.c.revision_id == revision_id
                    )
                )
                .mappings()
                .one()
            )
            return _revision(row)

    def prepare_temporary_zone_file(
        self,
        submission: TemporaryZoneSubmission,
        coordinate: KafkaCoordinate,
    ) -> Revision:
        """Durably accept one ordered full temporary-zone snapshot."""
        with self._engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:zone, 0))"),
                    {"zone": submission.zone_name},
                )
            existing = (
                connection.execute(
                    select(temporary_zone_file_inbox).where(
                        temporary_zone_file_inbox.c.event_source
                        == submission.event_source,
                        temporary_zone_file_inbox.c.event_id == submission.event_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                if existing["event_digest"] != submission.event_digest:
                    raise ValueError("TEMPORARY_ZONE_EVENT_CONFLICT")
                return _revision(
                    connection.execute(
                        select(zone_revision).where(
                            zone_revision.c.revision_id == existing["revision_id"]
                        )
                    )
                    .mappings()
                    .one()
                )
            coordinate_owner = connection.execute(
                select(temporary_zone_file_inbox.c.event_digest).where(
                    temporary_zone_file_inbox.c.kafka_topic == coordinate.topic,
                    temporary_zone_file_inbox.c.kafka_partition == coordinate.partition,
                    temporary_zone_file_inbox.c.kafka_offset == coordinate.offset,
                )
            ).scalar_one_or_none()
            if coordinate_owner is not None:
                raise ValueError("TEMPORARY_ZONE_COORDINATE_CONFLICT")
            file_owner = connection.execute(
                select(temporary_zone_file_inbox.c.event_digest).where(
                    temporary_zone_file_inbox.c.temporary_zone_file_id
                    == submission.temporary_zone_file_id
                )
            ).scalar_one_or_none()
            if file_owner is not None:
                raise ValueError("TEMPORARY_ZONE_FILE_ID_CONFLICT")
            catalogue = connection.execute(
                select(zone_catalog.c.delegated).where(
                    zone_catalog.c.zone_name == submission.zone_name
                )
            ).scalar_one_or_none()
            if catalogue is not True:
                raise ValueError("TEMPORARY_ZONE_NOT_IN_CURRENT_IANA_CATALOGUE")
            authoritative = connection.execute(
                select(zone_revision.c.revision_id)
                .where(
                    zone_revision.c.zone_name == submission.zone_name,
                    zone_revision.c.source_kind == "ICANN_CZDS",
                    zone_revision.c.state.not_in(("CANCELLED", "EXPIRED")),
                )
                .limit(1)
            ).scalar_one_or_none()
            if authoritative is not None:
                raise ValueError("TEMPORARY_ZONE_ALREADY_COVERED_BY_CZDS")
            active = connection.execute(
                select(zone_revision.c.revision_id)
                .where(
                    zone_revision.c.zone_name == submission.zone_name,
                    zone_revision.c.state.in_(_UNCOMMITTED_REVISION_STATES),
                )
                .limit(1)
            ).scalar_one_or_none()
            if active is not None:
                raise RuntimeError("TEMPORARY_ZONE_PREVIOUS_REVISION_ACTIVE")
            previous = (
                connection.execute(
                    select(zone_revision)
                    .where(
                        zone_revision.c.zone_name == submission.zone_name,
                        zone_revision.c.source_kind == "EXPERT_TEMPORARY",
                        zone_revision.c.committed_at.is_not(None),
                        zone_revision.c.normalized_object_key.is_not(None),
                        zone_revision.c.artifact_deleted_at.is_(None),
                    )
                    .order_by(zone_revision.c.committed_at.desc())
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )
            previous_file_id = (
                str(previous["provider_revision"]) if previous is not None else None
            )
            if previous_file_id != submission.previous_temporary_zone_file_id:
                raise ValueError("TEMPORARY_ZONE_PREDECESSOR_MISMATCH")
            revision_id = "zone-revision:" + str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "expert-temporary:" + submission.temporary_zone_file_id,
                )
            )
            connection.execute(
                insert(zone_revision).values(
                    revision_id=revision_id,
                    zone_name=submission.zone_name,
                    provider_revision=submission.temporary_zone_file_id,
                    source_kind="EXPERT_TEMPORARY",
                    previous_revision_id=(
                        str(previous["revision_id"]) if previous is not None else None
                    ),
                    state="SCHEDULED",
                    started_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
            inbox_id = (
                "sha256:"
                + hashlib.sha256(
                    f"{submission.event_source}\0{submission.event_id}".encode()
                ).hexdigest()
            )
            connection.execute(
                insert(temporary_zone_file_inbox).values(
                    inbox_id=inbox_id,
                    event_id=submission.event_id,
                    event_source=submission.event_source,
                    event_digest=submission.event_digest,
                    kafka_topic=coordinate.topic,
                    kafka_partition=coordinate.partition,
                    kafka_offset=coordinate.offset,
                    temporary_zone_file_id=submission.temporary_zone_file_id,
                    zone_name=submission.zone_name,
                    previous_temporary_zone_file_id=(
                        submission.previous_temporary_zone_file_id
                    ),
                    source_frontier_id=submission.source_frontier_id,
                    source_page_url=submission.source_page_url,
                    source_snapshot_digest=submission.source_snapshot_digest,
                    observed_at=submission.observed_at,
                    content_digest=submission.content_digest,
                    content_size=submission.content_size,
                    uncompressed_size=submission.uncompressed_size,
                    delegation_count=submission.delegation_count,
                    revision_id=revision_id,
                    state="PROCESSING",
                )
            )
            return _revision(
                connection.execute(
                    select(zone_revision).where(
                        zone_revision.c.revision_id == revision_id
                    )
                )
                .mappings()
                .one()
            )

    def complete_temporary_zone_file(self, event_digest: str) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(temporary_zone_file_inbox)
                .where(
                    temporary_zone_file_inbox.c.event_digest == event_digest,
                    temporary_zone_file_inbox.c.state.in_(("PROCESSING", "ACCEPTED")),
                )
                .values(
                    state="ACCEPTED",
                    error_code=None,
                    completed_at=datetime.now(UTC),
                )
            )
            if result.rowcount != 1:
                raise ValueError("TEMPORARY_ZONE_INBOX_STATE_INVALID")

    def reject_temporary_zone_file(
        self, event_digest: str, *, reason_code: str
    ) -> None:
        with self._engine.begin() as connection:
            row = connection.execute(
                select(temporary_zone_file_inbox.c.revision_id).where(
                    temporary_zone_file_inbox.c.event_digest == event_digest
                )
            ).scalar_one_or_none()
            if row is None:
                return
            connection.execute(
                update(zone_revision)
                .where(
                    zone_revision.c.revision_id == row,
                    zone_revision.c.state.not_in(("OUTBOX_READY", "PUBLISHED")),
                )
                .values(
                    state="FAILED",
                    failure_code=reason_code,
                    failure_detail="Temporary zone file rejected before publication.",
                    updated_at=datetime.now(UTC),
                )
            )
            connection.execute(
                update(temporary_zone_file_inbox)
                .where(temporary_zone_file_inbox.c.event_digest == event_digest)
                .values(
                    state="REJECTED",
                    error_code=reason_code,
                    completed_at=datetime.now(UTC),
                )
            )

    def quarantine_temporary_zone_file(
        self,
        coordinate: KafkaCoordinate,
        raw: bytes,
        reason_code: str,
    ) -> None:
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        quarantine_id = (
            "sha256:"
            + hashlib.sha256(
                f"{coordinate.topic}:{coordinate.partition}:{coordinate.offset}".encode()
            ).hexdigest()
        )
        with self._engine.begin() as connection:
            values = {
                "quarantine_id": quarantine_id,
                "kafka_topic": coordinate.topic,
                "kafka_partition": coordinate.partition,
                "kafka_offset": coordinate.offset,
                "payload_digest": digest,
                "payload": raw,
                "reason_code": reason_code[:128],
            }
            statement = (
                insert(temporary_zone_file_quarantine)
                .values(**values)
                .prefix_with("OR IGNORE")
                if connection.dialect.name == "sqlite"
                else pg_insert(temporary_zone_file_quarantine)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=(
                        temporary_zone_file_quarantine.c.kafka_topic,
                        temporary_zone_file_quarantine.c.kafka_partition,
                        temporary_zone_file_quarantine.c.kafka_offset,
                    )
                )
            )
            connection.execute(statement)

    @contextmanager
    def revision_lease(self, revision_id: str) -> Iterator[None]:
        """Prevent two workers from processing one revision concurrently."""
        connection = self._engine.connect()
        try:
            acquired = connection.execute(
                text("SELECT pg_try_advisory_lock(hashtextextended(:revision, 0))"),
                {"revision": revision_id},
            ).scalar_one()
            if not acquired:
                raise RevisionLeaseBusy("zone revision is already being processed")
            connection.commit()
            yield
        finally:
            try:
                connection.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:revision, 0))"),
                    {"revision": revision_id},
                )
            finally:
                connection.close()

    def revision(self, revision_id: str) -> Revision:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(zone_revision).where(
                        zone_revision.c.revision_id == revision_id
                    )
                )
                .mappings()
                .one()
            )
            return _revision(row)

    def record_existing_acquisition(
        self,
        revision_id: str,
        *,
        raw_digest: str,
        raw_size: int,
        provider_acquired_at: datetime,
    ) -> None:
        if provider_acquired_at.tzinfo is None:
            raise ValueError("provider acquisition time requires an explicit timezone")
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_revision)
                .where(
                    zone_revision.c.revision_id == revision_id,
                    zone_revision.c.raw_digest == raw_digest,
                    zone_revision.c.raw_size == raw_size,
                    zone_revision.c.state.in_(
                        ("COMMITTED", "DIFFING", "OUTBOX_READY", "PUBLISHED")
                    ),
                )
                .values(
                    provider_acquired_at=provider_acquired_at,
                    updated_at=datetime.now(UTC),
                )
            )
            if result.rowcount != 1:
                raise ValueError("existing acquisition does not match committed bytes")

    def latest_committed_before(self, revision: Revision) -> Revision | None:
        if revision.previous_revision_id is None:
            return None
        return self.revision(revision.previous_revision_id)

    def assert_predecessor_delta_ready(self, revision: Revision) -> None:
        """Fence delta creation until the predecessor has a complete outbox."""
        if revision.previous_revision_id is None:
            return
        previous = self.revision(revision.previous_revision_id)
        if previous.state not in {"OUTBOX_READY", "PUBLISHED"}:
            raise ValueError("previous zone revision delta is not ready")

    def set_revision_state(
        self, revision_id: str, state: str, **values: object
    ) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_revision)
                .where(zone_revision.c.revision_id == revision_id)
                .values(state=state, updated_at=datetime.now(UTC), **values)
            )
            if result.rowcount != 1:
                raise KeyError(revision_id)

    def record_download_progress(
        self,
        revision_id: str,
        *,
        expected_bytes: int | None,
        downloaded_bytes: int,
        started_at: datetime | None = None,
    ) -> None:
        if downloaded_bytes < 0 or (
            expected_bytes is not None and expected_bytes < downloaded_bytes
        ):
            raise ValueError("zone download progress is invalid")
        values: dict[str, object] = {
            "download_expected_bytes": expected_bytes,
            "downloaded_bytes": downloaded_bytes,
            "updated_at": datetime.now(UTC),
        }
        if started_at is not None:
            values["download_started_at"] = started_at
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_revision)
                .where(zone_revision.c.revision_id == revision_id)
                .values(**values)
            )
            if result.rowcount != 1:
                raise KeyError(revision_id)

    def expirable_incomplete_revisions(
        self, *, before: datetime, revision_id: str | None = None
    ) -> list[dict[str, Any]]:
        if before.tzinfo is None:
            raise ValueError("incomplete revision cutoff requires an explicit timezone")
        download_origin = func.coalesce(
            zone_revision.c.download_started_at,
            zone_revision.c.started_at,
        )
        with self._engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(
                        zone_revision.c.revision_id,
                        zone_revision.c.zone_name,
                        zone_revision.c.download_expected_bytes,
                        zone_revision.c.downloaded_bytes,
                        zone_revision.c.started_at,
                        zone_revision.c.download_started_at,
                    ).where(
                        zone_revision.c.state.in_(("DOWNLOADING", "FAILED")),
                        zone_revision.c.provider_acquired_at.is_(None),
                        download_origin < before,
                        zone_revision.c.transient_deleted_at.is_(None),
                        (
                            zone_revision.c.revision_id == revision_id
                            if revision_id is not None
                            else true()
                        ),
                        (
                            zone_revision.c.download_expected_bytes.is_(None)
                            | (
                                zone_revision.c.downloaded_bytes
                                < zone_revision.c.download_expected_bytes
                            )
                            | (
                                zone_revision.c.failure_code
                                == "IncompleteDownloadError"
                            )
                        ),
                    )
                ).mappings()
            ]

    def mark_incomplete_revision_expired(
        self,
        revision_id: str,
        *,
        deleted_bytes: int,
        reason: str = "PROVIDER_DAY_ROLLED_OVER",
    ) -> None:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(zone_revision)
                .where(
                    zone_revision.c.revision_id == revision_id,
                    zone_revision.c.state.in_(("DOWNLOADING", "FAILED")),
                    zone_revision.c.provider_acquired_at.is_(None),
                )
                .values(
                    state="EXPIRED",
                    transient_deleted_at=datetime.now(UTC),
                    transient_deleted_bytes=deleted_bytes,
                    transient_delete_reason=reason,
                    failure_code="INCOMPLETE_DOWNLOAD_EXPIRED",
                    failure_detail=(
                        "Incomplete provider bytes expired at the next UTC day and "
                        "were removed before a new CZDS revision."
                    ),
                    updated_at=datetime.now(UTC),
                )
            )
            if result.rowcount != 1:
                raise ValueError("incomplete zone revision is not expirable")

    def commit_normalized(
        self,
        revision_id: str,
        *,
        raw_path: str,
        raw_digest: str,
        raw_size: int,
        raw_gzip_encoded: bool,
        object_key: str,
        normalized_digest: str,
        normalized_artifact_digest: str,
        normalized_artifact_encoding: str,
        delegation_count: int,
        nameserver_record_count: int,
        rejected_record_count: int,
        provider_acquired_at: datetime,
    ) -> None:
        now = datetime.now(UTC)
        self.set_revision_state(
            revision_id,
            "COMMITTED",
            raw_path=raw_path,
            raw_digest=raw_digest,
            raw_size=raw_size,
            raw_gzip_encoded=raw_gzip_encoded,
            normalized_object_key=object_key,
            normalized_digest=normalized_digest,
            normalized_artifact_digest=normalized_artifact_digest,
            normalized_artifact_encoding=normalized_artifact_encoding,
            artifact_deleted_at=None,
            delegation_count=delegation_count,
            nameserver_record_count=nameserver_record_count,
            rejected_record_count=rejected_record_count,
            provider_acquired_at=provider_acquired_at,
            committed_at=now,
            failure_code=None,
            failure_detail=None,
        )

    def removed_domains(self, domain_names: Iterable[str]) -> set[str]:
        names = tuple(domain_names)
        if not names:
            return set()
        with self._engine.connect() as connection:
            return set(
                connection.execute(
                    select(delegation_tombstone.c.domain_name).where(
                        delegation_tombstone.c.domain_name.in_(names),
                        delegation_tombstone.c.reintroduced_revision_id.is_(None),
                    )
                ).scalars()
            )

    def append_delta_batch(
        self,
        *,
        revision: Revision,
        previous: Revision | None,
        batch_index: int,
        is_last_batch: bool,
        changes: tuple[DelegationDelta, ...],
    ) -> str:
        if len(changes) > 10_000:
            raise ValueError("domain delta batch exceeds the contract limit")
        event_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"domain-delta:{revision.revision_id}:{batch_index}",
            )
        )
        recorded_at = revision.committed_at or datetime.now(UTC)
        data: dict[str, object] = {
            "recorded_at": recorded_at.isoformat().replace("+00:00", "Z"),
            "schema_version": "1.0.0",
            "provenance": {
                "owner_context": "ZONE_INGESTION",
                "producer_id": "zone-ingestion",
                "producer_version": "0.1.0",
                "input_refs": [],
            },
            "delta_batch_id": event_id,
            "zone_name": revision.zone_name,
            "revision_id": revision.revision_id,
            "revision_digest": revision.normalized_digest,
            "batch_index": batch_index,
            "is_last_batch": is_last_batch,
            "changes": [change.as_dict() for change in changes],
        }
        if previous is not None:
            data["previous_revision_id"] = previous.revision_id
            data["previous_revision_digest"] = previous.normalized_digest
        cloud_event = {
            "specversion": "1.0",
            "id": event_id,
            "source": "urn:aelev:zone-ingestion",
            "type": "com.aelev.domain-delegation-delta-batch.v1",
            "time": data["recorded_at"],
            "subject": revision.zone_name,
            "datacontenttype": "application/json",
            "dataschema": "https://schemas.aelev.dev/events/v1#/$defs/DomainDelegationDeltaBatch",
            "correlationid": _revision_uuid(revision.revision_id),
            "causationid": _revision_uuid(
                revision.previous_revision_id or revision.revision_id
            ),
            "traceparent": _traceparent(event_id),
            "data": data,
        }
        # The first full-size and final boundary batches prove the canonical
        # envelope and item representation.  Every intermediate batch is made
        # by the same closed serializer from records already checked by the
        # normalized-revision iterator.  A full JSON Schema walk over hundreds
        # of millions of identical item shapes would make a revision unusable.
        if batch_index == 0 or is_last_batch:
            validate_event("DomainDelegationDeltaBatch", cloud_event)
        encoded = json.dumps(cloud_event, sort_keys=True, separators=(",", ":"))
        digest = f"sha256:{hashlib.sha256(encoded.encode()).hexdigest()}"
        with self._engine.begin() as connection:
            existing = connection.execute(
                select(outbox_event.c.payload_digest).where(
                    outbox_event.c.event_id == event_id
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing != digest:
                    raise ValueError("outbox event id collision")
                return event_id
            connection.execute(
                insert(outbox_event).values(
                    event_id=event_id,
                    revision_id=revision.revision_id,
                    aggregate_key=revision.zone_name,
                    topic="discovery.domain-delegation-deltas.v1",
                    event_type=cloud_event["type"],
                    payload=cloud_event,
                    payload_size=len(encoded.encode()),
                    payload_digest=digest,
                )
            )
            transitions = tuple(
                change
                for change in changes
                if change.operation in {"REMOVED", "REINTRODUCED"}
            )
            if transitions:
                lifecycle_outbox: list[dict[str, object]] = []
                existing_generations = {
                    str(row.domain_name): int(row.generation)
                    for row in connection.execute(
                        select(
                            delegation_tombstone.c.domain_name,
                            delegation_tombstone.c.generation,
                        ).where(
                            delegation_tombstone.c.domain_name.in_(
                                tuple(change.domain_name for change in transitions)
                            )
                        )
                    )
                }
                for change in transitions:
                    current = existing_generations.get(change.domain_name)
                    if change.operation == "REINTRODUCED" and current is None:
                        raise ValueError("REINTRODUCED_WITHOUT_REMOVAL_GENERATION")
                    generation = (current or 1) + (
                        1 if change.operation == "REINTRODUCED" else 0
                    )
                    lifecycle_id = str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            "domain-delegation-lifecycle:"
                            f"{revision.revision_id}:{change.domain_name}:"
                            f"{change.operation}",
                        )
                    )
                    lifecycle_data: dict[str, object] = {
                        "recorded_at": recorded_at.isoformat().replace("+00:00", "Z"),
                        "schema_version": "1.0.0",
                        "provenance": {
                            "owner_context": "ZONE_INGESTION",
                            "producer_id": "zone-ingestion",
                            "producer_version": "0.1.0",
                            "input_refs": [
                                {"id": revision.revision_id, "version": "1"}
                            ],
                        },
                        "lifecycle_event_id": lifecycle_id,
                        "domain_name": change.domain_name,
                        "zone_name": revision.zone_name,
                        "delegation_generation": generation,
                        "state": (
                            "REMOVED" if change.operation == "REMOVED" else "ACTIVE"
                        ),
                        "operation": change.operation,
                        "zone_revision_id": revision.revision_id,
                        "zone_revision_digest": revision.normalized_digest,
                    }
                    if previous is not None:
                        lifecycle_data["previous_zone_revision_id"] = (
                            previous.revision_id
                        )
                    lifecycle_event = {
                        "specversion": "1.0",
                        "id": lifecycle_id,
                        "source": "urn:aelev:zone-ingestion",
                        "type": "com.aelev.domain-delegation-lifecycle-changed.v1",
                        "time": lifecycle_data["recorded_at"],
                        "subject": change.domain_name,
                        "datacontenttype": "application/json",
                        "dataschema": (
                            "https://schemas.aelev.dev/events/v1#/$defs/"
                            "DomainDelegationLifecycleChanged"
                        ),
                        "correlationid": _revision_uuid(revision.revision_id),
                        "causationid": event_id,
                        "traceparent": _traceparent(lifecycle_id),
                        "data": lifecycle_data,
                    }
                    validate_event("DomainDelegationLifecycleChanged", lifecycle_event)
                    lifecycle_encoded = json.dumps(
                        lifecycle_event, sort_keys=True, separators=(",", ":")
                    )
                    lifecycle_outbox.append(
                        {
                            "event_id": lifecycle_id,
                            "revision_id": revision.revision_id,
                            "aggregate_key": change.domain_name,
                            "topic": "discovery.domain-delegation-lifecycle.v1",
                            "event_type": lifecycle_event["type"],
                            "payload": lifecycle_event,
                            "payload_size": len(lifecycle_encoded.encode()),
                            "payload_digest": "sha256:"
                            + hashlib.sha256(lifecycle_encoded.encode()).hexdigest(),
                        }
                    )
                connection.execute(insert(outbox_event), lifecycle_outbox)
            removed = tuple(
                change.domain_name
                for change in changes
                if change.operation == "REMOVED"
            )
            if removed:
                statement = pg_insert(delegation_tombstone).values(
                    [
                        {
                            "domain_name": name,
                            "zone_name": revision.zone_name,
                            "removed_revision_id": revision.revision_id,
                        }
                        for name in removed
                    ]
                )
                connection.execute(
                    statement.on_conflict_do_update(
                        index_elements=[delegation_tombstone.c.domain_name],
                        set_={
                            "removed_revision_id": revision.revision_id,
                            "removed_at": datetime.now(UTC),
                            "reintroduced_revision_id": None,
                            "generation": delegation_tombstone.c.generation,
                        },
                    )
                )
            reintroduced = tuple(
                change.domain_name
                for change in changes
                if change.operation == "REINTRODUCED"
            )
            if reintroduced:
                connection.execute(
                    update(delegation_tombstone)
                    .where(delegation_tombstone.c.domain_name.in_(reintroduced))
                    .values(
                        reintroduced_revision_id=revision.revision_id,
                        generation=delegation_tombstone.c.generation + 1,
                    )
                )
            connection.execute(
                update(zone_revision)
                .where(zone_revision.c.revision_id == revision.revision_id)
                .values(
                    state="OUTBOX_READY" if is_last_batch else "DIFFING",
                    next_checkpoint=batch_index + 1,
                    added_delta_count=(
                        zone_revision.c.added_delta_count
                        + sum(change.operation == "ADDED" for change in changes)
                    ),
                    removed_delta_count=(
                        zone_revision.c.removed_delta_count
                        + sum(change.operation == "REMOVED" for change in changes)
                    ),
                    nameservers_changed_delta_count=(
                        zone_revision.c.nameservers_changed_delta_count
                        + sum(
                            change.operation == "NAMESERVERS_CHANGED"
                            for change in changes
                        )
                    ),
                    reintroduced_delta_count=(
                        zone_revision.c.reintroduced_delta_count
                        + sum(change.operation == "REINTRODUCED" for change in changes)
                    ),
                    updated_at=datetime.now(UTC),
                )
            )
        return event_id

    def pending_outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        earlier = outbox_event.alias("earlier_outbox")
        with self._engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(outbox_event)
                    .join(
                        zone_revision,
                        zone_revision.c.revision_id == outbox_event.c.revision_id,
                    )
                    .where(
                        outbox_event.c.published_at.is_(None),
                        outbox_event.c.payload.is_not(None),
                        zone_revision.c.desired_state == "RUNNING",
                        ~select(earlier.c.event_id)
                        .where(
                            earlier.c.aggregate_key == outbox_event.c.aggregate_key,
                            earlier.c.revision_id != outbox_event.c.revision_id,
                            earlier.c.published_at.is_(None),
                            (
                                (earlier.c.created_at < outbox_event.c.created_at)
                                | (
                                    (earlier.c.created_at == outbox_event.c.created_at)
                                    & (earlier.c.event_id < outbox_event.c.event_id)
                                )
                            ),
                        )
                        .exists(),
                    )
                    .order_by(outbox_event.c.created_at, outbox_event.c.event_id)
                    .limit(limit)
                ).mappings()
            ]

    def compact_delivered_payloads(self, *, retention_seconds: int) -> tuple[int, int]:
        if retention_seconds < 0:
            raise ValueError("outbox payload retention cannot be negative")
        cutoff = datetime.now(UTC) - timedelta(seconds=retention_seconds)
        with self._engine.begin() as connection:
            # The outbox is a rebuildable publication projection. Its body may
            # move to the immutable compressed archive, never disappear merely
            # because Kafka acknowledged it or a calendar interval elapsed.
            outbox_result = connection.execute(
                text("""
                    UPDATE outbox_event o SET payload=NULL,payload_compacted_at=now()
                    WHERE o.published_at IS NOT NULL AND o.published_at<=:cutoff
                      AND o.payload IS NOT NULL
                      AND EXISTS(SELECT 1 FROM delivery_archive a
                          WHERE a.event_id=o.event_id
                            AND a.source_digest=o.payload_digest)
                """),
                {"cutoff": cutoff},
            )
            quarantine_result = connection.execute(
                update(outbox_event_quarantine)
                .where(
                    outbox_event_quarantine.c.quarantined_at <= cutoff,
                    outbox_event_quarantine.c.payload.is_not(None),
                )
                .values(payload=null(), payload_compacted_at=datetime.now(UTC))
            )
        return int(outbox_result.rowcount or 0), int(quarantine_result.rowcount or 0)

    def mark_outbox_published(self, event_id: str) -> None:
        self.mark_outbox_published_many((event_id,))

    def mark_outbox_published_many(self, event_ids: Iterable[str]) -> None:
        identifiers = tuple(event_ids)
        if not identifiers:
            return
        with self._engine.begin() as connection:
            event_rows = connection.execute(
                select(outbox_event.c.revision_id).where(
                    outbox_event.c.event_id.in_(identifiers)
                )
            ).scalars()
            revision_ids = {str(revision_id) for revision_id in event_rows}
            connection.execute(
                update(outbox_event)
                .where(outbox_event.c.event_id.in_(identifiers))
                .values(
                    published_at=datetime.now(UTC),
                    publish_attempts=outbox_event.c.publish_attempts + 1,
                    last_error=None,
                )
            )
            for revision_id in revision_ids:
                revision_row = (
                    connection.execute(
                        select(zone_revision.c.state, zone_revision.c.zone_name).where(
                            zone_revision.c.revision_id == revision_id
                        )
                    )
                    .mappings()
                    .one()
                )
                if revision_row["state"] != "OUTBOX_READY":
                    continue
                pending = connection.execute(
                    select(func.count())
                    .select_from(outbox_event)
                    .where(
                        outbox_event.c.revision_id == revision_id,
                        outbox_event.c.published_at.is_(None),
                    )
                ).scalar_one()
                if pending == 0:
                    connection.execute(
                        update(zone_revision)
                        .where(zone_revision.c.revision_id == revision_id)
                        .values(
                            state="PUBLISHED",
                            published_at=datetime.now(UTC),
                            failure_code=None,
                            failure_detail=None,
                            updated_at=datetime.now(UTC),
                        )
                    )

    @staticmethod
    def _set_zone_enabled(
        connection: Connection, zone_name: str, enabled: bool
    ) -> None:
        result = connection.execute(
            update(zone_catalog)
            .where(
                zone_catalog.c.zone_name == zone_name,
                zone_catalog.c.delegated.is_(True),
            )
            .values(enabled=enabled, updated_at=datetime.now(UTC))
        )
        if result.rowcount != 1:
            raise ValueError("zone is absent from current IANA catalogue")

    @staticmethod
    def _put_grant(
        connection: Connection,
        *,
        zone_name: str,
        expires_at: datetime,
        minimum_interval_seconds: int,
        valid_from: datetime,
    ) -> str:
        if minimum_interval_seconds < 86_400:
            raise ValueError("CZDS interval cannot be shorter than 24 hours")
        if expires_at.tzinfo is None or valid_from.tzinfo is None:
            raise ValueError("CZDS grant timestamps require an explicit timezone")
        if expires_at <= valid_from:
            raise ValueError("CZDS grant must expire in the future")
        grant_id = f"czds:{zone_name}"
        known_zone = connection.execute(
            select(zone_catalog.c.zone_name).where(
                zone_catalog.c.zone_name == zone_name,
                zone_catalog.c.delegated.is_(True),
            )
        ).scalar_one_or_none()
        if known_zone is None:
            raise ValueError("zone is absent from current IANA catalogue")
        current = connection.execute(
            select(zone_access_grant.c.grant_id).where(
                zone_access_grant.c.grant_id == grant_id
            )
        ).scalar_one_or_none()
        values = {
            "zone_name": zone_name,
            "provider": "ICANN_CZDS",
            "valid_from": valid_from,
            "expires_at": expires_at,
            "minimum_interval_seconds": minimum_interval_seconds,
            "state": "ACTIVE",
            "provider_request_id": None,
            "provider_status": "MANUAL_OVERRIDE",
            "provider_auto_renew": None,
            "provider_checked_at": None,
            "updated_at": datetime.now(UTC),
        }
        if current is None:
            connection.execute(
                insert(zone_access_grant).values(grant_id=grant_id, **values)
            )
        else:
            connection.execute(
                update(zone_access_grant)
                .where(zone_access_grant.c.grant_id == grant_id)
                .values(**values)
            )
        return grant_id

    def _record_mutation(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        action: str,
        zone_name: str | None,
        request: dict[str, object],
        mutate: Callable[[Connection], dict[str, object]],
    ) -> dict[str, object]:
        request_digest = _request_digest(request)
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(operator_command).values(
                        idempotency_key=idempotency_key,
                        request_digest=request_digest,
                        actor_id=actor_id,
                        action=action,
                        zone_name=zone_name,
                        result={},
                    )
                )
                result = mutate(connection)
                connection.execute(
                    update(operator_command)
                    .where(operator_command.c.idempotency_key == idempotency_key)
                    .values(result=result)
                )
                return result
        except IntegrityError as error:
            with self._engine.connect() as connection:
                existing = (
                    connection.execute(
                        select(operator_command).where(
                            operator_command.c.idempotency_key == idempotency_key
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if existing is None:
                raise error
            if existing["request_digest"] != request_digest:
                raise ValueError(
                    "idempotency key was used for another request"
                ) from None
            return dict(existing["result"])

    def record_command(
        self,
        *,
        idempotency_key: str,
        actor_id: str,
        action: str,
        zone_name: str | None,
        request: dict[str, object],
        result: dict[str, object],
    ) -> dict[str, object]:
        request_digest = _request_digest(request)
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(operator_command).values(
                        idempotency_key=idempotency_key,
                        request_digest=request_digest,
                        actor_id=actor_id,
                        action=action,
                        zone_name=zone_name,
                        result=result,
                    )
                )
        except IntegrityError:
            with self._engine.connect() as connection:
                existing = (
                    connection.execute(
                        select(operator_command).where(
                            operator_command.c.idempotency_key == idempotency_key
                        )
                    )
                    .mappings()
                    .one()
                )
            if existing["request_digest"] != request_digest:
                raise ValueError(
                    "idempotency key was used for another request"
                ) from None
            return dict(existing["result"])
        return result


def _revision(row: Any) -> Revision:
    return Revision(
        revision_id=row["revision_id"],
        zone_name=row["zone_name"],
        provider_revision=row["provider_revision"],
        previous_revision_id=row["previous_revision_id"],
        state=row["state"],
        normalized_object_key=row["normalized_object_key"],
        normalized_digest=row["normalized_digest"],
        normalized_artifact_digest=row["normalized_artifact_digest"],
        normalized_artifact_encoding=row["normalized_artifact_encoding"],
        artifact_deleted_at=(
            _aware(row["artifact_deleted_at"]) if row["artifact_deleted_at"] else None
        ),
        delegation_count=row["delegation_count"],
        next_checkpoint=row["next_checkpoint"],
        desired_state=row["desired_state"],
        resume_state=row["resume_state"],
        started_at=_aware(row["started_at"]),
        provider_acquired_at=(
            _aware(row["provider_acquired_at"]) if row["provider_acquired_at"] else None
        ),
        committed_at=(_aware(row["committed_at"]) if row["committed_at"] else None),
        published_at=(_aware(row["published_at"]) if row["published_at"] else None),
        download_expected_bytes=row["download_expected_bytes"],
        downloaded_bytes=row["downloaded_bytes"],
        download_started_at=(
            _aware(row["download_started_at"]) if row["download_started_at"] else None
        ),
        transient_deleted_at=(
            _aware(row["transient_deleted_at"]) if row["transient_deleted_at"] else None
        ),
        transient_deleted_bytes=row["transient_deleted_bytes"],
        transient_delete_reason=row["transient_delete_reason"],
        source_kind=row["source_kind"],
    )


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _request_digest(request: dict[str, object]) -> str:
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


def _revision_uuid(revision_id: str) -> str:
    _, separator, value = revision_id.partition(":")
    if not separator:
        raise ValueError("zone revision id is invalid")
    return str(uuid.UUID(value))


def _traceparent(event_id: str) -> str:
    digest = hashlib.sha256(event_id.encode()).hexdigest()
    return f"00-{digest[:32]}-{digest[32:48]}-01"
