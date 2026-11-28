"""PostgreSQL owner state, durable inbox/outbox and fenced work leases."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypedDict, cast

from sqlalchemy import Connection, Engine, create_engine, text

from . import compute_journal
from .contracts import (
    PACKAGE_REVOKED_TOPIC,
    PACKAGE_REVOKED_TYPE,
    PACKAGE_TOPIC,
    PACKAGE_TYPE,
    PACKAGE_V1_REVOKED_TOPIC,
    PACKAGE_V1_REVOKED_TYPE,
    PACKAGE_V1_TYPE,
    PACKAGE_V2_REVOKED_TOPIC,
    PACKAGE_V2_REVOKED_TYPE,
    PACKAGE_V2_TYPE,
    PACKAGE_V3_REVOKED_TOPIC,
    PACKAGE_V3_REVOKED_TYPE,
    PACKAGE_V3_TYPE,
    PACKAGE_V4_REVOKED_TOPIC,
    PACKAGE_V4_REVOKED_TYPE,
    PACKAGE_V4_TYPE,
    REVOKED_TYPE,
    SCOPE_TYPE,
    SCOPE_V2_TYPE,
    USER_ADMITTED_TYPE,
    USER_REVOKED_TYPE,
    USER_TARGET_ADMITTED_TYPE,
    USER_TARGET_REVOKED_TYPE,
    cloud_event,
    digest,
    encode,
    parse_advance_event,
    parse_scope_event,
    validate_operator_output,
)
from .database import database_url as _database_url
from .publication_review import bind_result as bind_publication_review

if TYPE_CHECKING:
    from .research import Document

HEAD = "20261126_0014"
ROLES = ("consumer", "worker", "outbox")


def database_url() -> str:
    return _database_url()


def save_document_snapshot(
    connection: Connection, lease: Lease, document: Document, kind: str
) -> str:
    """Share the existing immutable snapshot write with a cursor transaction."""
    from .research import SAFE_HEADERS

    if kind not in {"ROBOTS", "DOCUMENT"} or len(document.body) > 524_288:
        raise ValueError("DSS_DOCUMENT_SNAPSHOT_INVALID")
    headers = {
        key: value for key, value in document.headers.items() if key in SAFE_HEADERS
    }
    projection = document.projection()
    identifier = digest(
        encode(
            {
                "job_id": lease.job_id,
                "attempt": lease.attempt,
                "url": document.url,
                "status": document.status,
                "kind": kind,
                "headers": headers,
                "body_digest": document.content_digest,
                "projection": projection,
            }
        )
    )
    current = connection.execute(
        text(
            "SELECT j.job_id FROM deep_job j "
            "JOIN deep_acceptance a USING(acceptance_id) "
            "WHERE j.job_id=:job AND j.attempt=:attempt AND j.worker_id=:worker "
            "AND j.state='RUNNING' AND j.lease_until>=now() "
            "AND a.active FOR UPDATE OF j"
        ),
        {"job": lease.job_id, "attempt": lease.attempt, "worker": lease.worker_id},
    ).scalar_one_or_none()
    if current is None:
        raise ValueError("DSS_WORK_LEASE_LOST")
    connection.execute(
        text(
            "INSERT INTO deep_document_snapshot("
            "snapshot_id,job_id,attempt,target_id,kind,url,status,headers,content_type,"
            "body,body_digest,projection) VALUES(:id,:job,:attempt,:target,:kind,:url,"
            ":status,CAST(:headers AS jsonb),:content_type,:body,:digest,"
            "CAST(:projection AS jsonb)) ON CONFLICT(snapshot_id) DO NOTHING"
        ),
        {
            "id": identifier,
            "job": lease.job_id,
            "attempt": lease.attempt,
            "target": lease.target_id,
            "kind": kind,
            "url": document.url,
            "status": document.status,
            "headers": encode(headers).decode(),
            "content_type": document.content_type,
            "body": document.body,
            "digest": document.content_digest,
            "projection": encode(projection).decode(),
        },
    )
    return identifier


@dataclass(frozen=True)
class Lease:
    job_id: str
    acceptance_id: str
    site_id: str
    site_url: str
    target_id: str
    target_url: str
    target_kind: str
    policy_ref: str
    source_job_id: str
    admission_source: str
    source_event_id: str
    source_reference_id: str
    override_previous_stages: bool
    attempt: int
    worker_id: str
    selection_source: str
    selection_id: str | None
    operator_guidance: dict[str, object] | None
    effective_policy_ref: str | None = None


class Snapshot(TypedDict):
    queue_depth: int
    active: int
    review: int
    technical_failures: int
    enrichment_pending: int
    suitable: int
    unsuitable: int
    completed_hour: int
    completed_day: int
    received: int
    user_list_domains: int
    packages: int
    locations: int
    sections: int
    pages: int
    worker_state: str
    worker_revision: int
    scope_mode: str
    scope_revision: int
    items: list[dict[str, object]]


class Repository:
    def __init__(self, database_url: str) -> None:
        self.engine: Engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            hide_parameters=True,
        )

    def verify_schema(self) -> None:
        with self.engine.connect() as connection:
            identity = connection.execute(
                text("SELECT owner,schema_version FROM deep_identity")
            ).one()
            head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            roles = connection.execute(
                text("SELECT role FROM deep_process_control ORDER BY role")
            ).scalars()
            if identity != ("deep-screening", 14) or head != HEAD:
                raise RuntimeError("DSS_SCHEMA_NOT_READY")
            if set(roles) != set(ROLES):
                raise RuntimeError("DSS_PROCESS_CONTROL_INVALID")

    def desired_state(self, role: str) -> tuple[str, int]:
        if role not in ROLES:
            raise ValueError("DSS_PROCESS_ROLE_INVALID")
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT desired_state,revision FROM deep_process_control "
                    "WHERE role=:role"
                ),
                {"role": role},
            ).one()
            return cast(str, row.desired_state), cast(int, row.revision)

    def command(
        self,
        role: str,
        action: str,
        expected_revision: int,
        actor_id: str,
        rationale: str,
    ) -> dict[str, object]:
        if role != "worker" or action not in {"PAUSE", "RESUME"}:
            raise ValueError("DSS_PROCESS_COMMAND_INVALID")
        if not actor_id or not rationale or len(rationale) > 1000:
            raise ValueError("DSS_PROCESS_COMMAND_INVALID")
        command_id = str(uuid.uuid4())
        with self.engine.begin() as connection:
            row = connection.execute(
                text(
                    "SELECT desired_state,revision FROM deep_process_control "
                    "WHERE role=:role FOR UPDATE"
                ),
                {"role": role},
            ).one()
            if row.revision != expected_revision:
                raise ValueError("DSS_PROCESS_REVISION_CONFLICT")
            if (
                action == "RESUME"
                and connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_single_step WHERE "
                        "state='RUNNING')"
                    )
                ).scalar_one()
            ):
                raise ValueError("DSS_SINGLE_STEP_ALREADY_RUNNING")
            desired = "RUNNING" if action == "RESUME" else "PAUSED"
            revision = expected_revision + 1
            connection.execute(
                text(
                    "UPDATE deep_process_control SET desired_state=:desired,"
                    "revision=:revision,updated_at=now() WHERE role=:role"
                ),
                {"desired": desired, "revision": revision, "role": role},
            )
            connection.execute(
                text(
                    "INSERT INTO deep_process_command(command_id,role,action,"
                    "expected_revision,resulting_revision,actor_id,rationale) "
                    "VALUES(:id,:role,:action,:expected,:result,:actor,:rationale)"
                ),
                {
                    "id": command_id,
                    "role": role,
                    "action": action,
                    "expected": expected_revision,
                    "result": revision,
                    "actor": actor_id,
                    "rationale": rationale,
                },
            )
        return {
            "command_id": command_id,
            "role": role,
            "desired_state": desired,
            "revision": revision,
        }

    def ingest(self, raw: bytes) -> bool:
        try:
            loaded = cast(dict[str, object], json.loads(raw))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("DSS_INPUT_EVENT_INVALID") from error
        source = loaded.get("source")
        if source == "urn:aelev:advance-screening":
            event_id, event_type, data = parse_advance_event(raw)
        elif source == "urn:aelev:discovery-scope":
            event_id, event_type, data = parse_scope_event(raw)
        else:
            raise ValueError("DSS_INPUT_EVENT_SOURCE_INVALID")
        raw_digest = digest(raw)
        with self.engine.begin() as connection:
            existing = connection.execute(
                text("SELECT payload_digest FROM deep_inbox WHERE event_id=:id"),
                {"id": event_id},
            ).scalar_one_or_none()
            if existing is not None:
                if existing != raw_digest:
                    raise ValueError("DSS_EVENT_ID_COLLISION")
                return False
            connection.execute(
                text(
                    "INSERT INTO deep_inbox(event_id,event_type,payload_digest,"
                    "payload) "
                    "VALUES(:id,:type,:digest,:payload)"
                ),
                {
                    "id": event_id,
                    "type": event_type,
                    "digest": raw_digest,
                    "payload": raw,
                },
            )
            if event_type in {
                SCOPE_TYPE,
                SCOPE_V2_TYPE,
                USER_ADMITTED_TYPE,
                USER_REVOKED_TYPE,
                USER_TARGET_ADMITTED_TYPE,
                USER_TARGET_REVOKED_TYPE,
            }:
                self._apply_scope_event(connection, event_id, event_type, data)
                return True
            acceptance_id = cast(str, data["acceptance_id"])
            site_id = cast(str, data["site_id"])
            current_target_id = site_id
            if event_type == REVOKED_TYPE:
                self._revoke(connection, event_id, acceptance_id, site_id)
                return True
            revoked = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_revocation "
                    "WHERE acceptance_id=:acceptance)"
                ),
                {"acceptance": acceptance_id},
            ).scalar_one()
            connection.execute(
                text(
                    "UPDATE deep_acceptance SET active=false,revoked_at=now() "
                    "WHERE target_id=:target AND acceptance_id<>:acceptance AND "
                    "admission_source='ADVANCE_SCREENING' AND revoked_at IS NULL"
                ),
                {"target": current_target_id, "acceptance": acceptance_id},
            )
            connection.execute(
                text(
                    "UPDATE deep_job SET state='CANCELLED',finished_at=now(),"
                    "lease_until=NULL,worker_id=NULL,revision=revision+1 WHERE "
                    "acceptance_id IN (SELECT acceptance_id FROM deep_acceptance "
                    "WHERE target_id=:target AND admission_source='ADVANCE_SCREENING' "
                    "AND acceptance_id<>:acceptance) AND state IN "
                    "('PENDING','RETRY','RUNNING','REVIEW')"
                ),
                {"target": current_target_id, "acceptance": acceptance_id},
            )
            mode = connection.execute(
                text("SELECT mode FROM deep_scope_state WHERE scope_id='discovery'")
            ).scalar_one()
            user_override = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_acceptance WHERE "
                    "target_id=:target AND admission_source IN "
                    "('USER_DOMAIN_LIST','USER_RESEARCH_TARGET') "
                    "AND revoked_at IS NULL)"
                ),
                {"target": current_target_id},
            ).scalar_one()
            selected = mode in {"INTERNET", "INTERNET_AND_USER_LIST"} and not (
                mode == "INTERNET_AND_USER_LIST" and user_override
            )
            connection.execute(
                text(
                    "INSERT INTO deep_acceptance(acceptance_id,site_id,site_url,"
                    "target_id,target_url,target_kind,origin_id,origin_url,"
                    "policy_ref,source_job_id,frontier_id,active,revoked_at,"
                    "admission_source,source_event_id,source_reference_id,"
                    "override_previous_stages) "
                    "VALUES(:acceptance,:site,:url,:target,:url,'ORIGIN',:site,:url,"
                    ":policy,:source_job,:frontier,"
                    ":active,NULL,'ADVANCE_SCREENING',:event,:reference,false) "
                    "ON CONFLICT (acceptance_id) DO UPDATE SET active=:active,"
                    "source_event_id=:event"
                ),
                {
                    "acceptance": acceptance_id,
                    "site": site_id,
                    "target": current_target_id,
                    "url": data["site_url"],
                    "policy": data["policy_ref"],
                    "source_job": data["source_job_id"],
                    "frontier": data["frontier_id"],
                    "active": not revoked and selected,
                    "event": event_id,
                    "reference": acceptance_id,
                },
            )
            if revoked:
                return True
            self._recompute_site(connection, current_target_id)
        return True

    def _apply_scope_event(
        self,
        connection: Any,
        event_id: str,
        event_type: str,
        data: dict[str, object],
    ) -> None:
        if event_type in {SCOPE_TYPE, SCOPE_V2_TYPE}:
            current = (
                connection.execute(
                    text(
                        "SELECT scope_revision,pending_revision FROM "
                        "deep_scope_state WHERE scope_id='discovery' FOR UPDATE"
                    )
                )
                .mappings()
                .one()
            )
            revision = cast(int, data["scope_revision"])
            if revision <= cast(int, current["scope_revision"]):
                return
            pending_revision = current["pending_revision"]
            if pending_revision is not None and revision < cast(int, pending_revision):
                return
            connection.execute(
                text(
                    "UPDATE deep_scope_state SET pending_revision=:revision,"
                    "pending_mode=:mode,pending_list_version=:version,"
                    "pending_list_digest=:digest,pending_entry_count=:count,"
                    "updated_at=now() "
                    "WHERE scope_id='discovery'"
                ),
                {
                    "revision": revision,
                    "mode": data["mode"],
                    "version": data["list_version"],
                    "digest": data["list_digest"],
                    "count": data["entry_count"],
                },
            )
            self._activate_pending_scope(connection)
            return
        admission_id = cast(str, data["admission_id"])
        site_id = cast(str, data.get("site_id", data["origin_id"]))
        current_target_id = cast(str, data.get("target_id", site_id))
        if event_type in {USER_REVOKED_TYPE, USER_TARGET_REVOKED_TYPE}:
            current_revision = connection.execute(
                text(
                    "SELECT scope_revision FROM deep_scope_state "
                    "WHERE scope_id='discovery'"
                )
            ).scalar_one()
            if cast(int, data["scope_revision"]) <= cast(int, current_revision):
                self._revoke(
                    connection, event_id, admission_id, site_id, current_target_id
                )
                self._recompute_site(connection, current_target_id)
            else:
                connection.execute(
                    text(
                        "INSERT INTO deep_revocation(acceptance_id,site_id,target_id,"
                        "event_id) VALUES(:acceptance,:site,:target,:event) ON CONFLICT"
                        "(acceptance_id) "
                        "DO NOTHING"
                    ),
                    {
                        "acceptance": admission_id,
                        "site": site_id,
                        "target": current_target_id,
                        "event": event_id,
                    },
                )
            self._activate_pending_scope(connection)
            return
        revoked = connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM deep_revocation "
                "WHERE acceptance_id=:admission)"
            ),
            {"admission": admission_id},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO deep_acceptance(acceptance_id,site_id,site_url,"
                "target_id,target_url,target_kind,origin_id,origin_url,"
                "policy_ref,source_job_id,frontier_id,active,revoked_at,"
                "admission_source,source_event_id,source_reference_id,"
                "override_previous_stages) VALUES(:admission,:site,:url,:target,"
                ":target_url,:target_kind,:site,:url,:scope,"
                ":entry,:entry,false,:revoked_at,:source,:event,"
                ":entry,true) "
                "ON CONFLICT(acceptance_id) DO UPDATE SET site_url=:url,"
                "policy_ref=:scope,source_event_id=:event"
            ),
            {
                "admission": admission_id,
                "site": site_id,
                "url": data.get("origin_url", data["site_url"]),
                "target": current_target_id,
                "target_url": data.get("target_url", data["site_url"]),
                "target_kind": data.get("target_kind", "ORIGIN"),
                "source": (
                    "USER_RESEARCH_TARGET"
                    if event_type == USER_TARGET_ADMITTED_TYPE
                    else "USER_DOMAIN_LIST"
                ),
                "scope": data["list_digest"],
                "entry": data["entry_id"],
                "event": event_id,
                "revoked_at": datetime.now(UTC) if revoked else None,
            },
        )
        self._activate_pending_scope(connection)
        current_digest = connection.execute(
            text("SELECT list_digest FROM deep_scope_state WHERE scope_id='discovery'")
        ).scalar_one()
        if data["list_digest"] == current_digest:
            self._recompute_site(connection, current_target_id)

    def _activate_pending_scope(self, connection: Any) -> None:
        pending = (
            connection.execute(
                text(
                    "SELECT pending_revision,pending_mode,pending_list_version,"
                    "pending_list_digest,pending_entry_count FROM deep_scope_state "
                    "WHERE scope_id='discovery' FOR UPDATE"
                )
            )
            .mappings()
            .one()
        )
        if pending["pending_revision"] is None:
            return
        observed = connection.execute(
            text(
                "SELECT count(*) FROM deep_acceptance WHERE admission_source "
                "IN ('USER_DOMAIN_LIST','USER_RESEARCH_TARGET') AND policy_ref=:digest "
                "AND revoked_at IS NULL"
            ),
            {"digest": pending["pending_list_digest"]},
        ).scalar_one()
        if cast(int, observed) != cast(int, pending["pending_entry_count"]):
            return
        connection.execute(
            text(
                "UPDATE deep_acceptance SET active=false,revoked_at=coalesce("
                "revoked_at,now()) WHERE acceptance_id IN (SELECT acceptance_id "
                "FROM deep_revocation)"
            )
        )
        connection.execute(
            text(
                "UPDATE deep_scope_state SET scope_revision=pending_revision,"
                "mode=pending_mode,list_version=pending_list_version,"
                "list_digest=pending_list_digest,list_entry_count="
                "pending_entry_count,pending_revision=NULL,pending_mode=NULL,"
                "pending_list_version=NULL,pending_list_digest=NULL,"
                "pending_entry_count=NULL,updated_at=now() WHERE "
                "scope_id='discovery'"
            )
        )
        sites = connection.execute(
            text("SELECT DISTINCT target_id FROM deep_acceptance")
        ).scalars()
        for current_site_id in sites:
            self._recompute_site(connection, cast(str, current_site_id))

    def _recompute_site(self, connection: Any, site_id: str) -> None:
        scope = (
            connection.execute(
                text(
                    "SELECT mode,list_digest FROM deep_scope_state "
                    "WHERE scope_id='discovery'"
                )
            )
            .mappings()
            .one()
        )
        mode = cast(str, scope["mode"])
        current_list_digest = cast(str, scope["list_digest"])
        rows = list(
            connection.execute(
                text(
                    "SELECT acceptance_id,admission_source,policy_ref FROM "
                    "deep_acceptance "
                    "WHERE target_id=:site AND revoked_at IS NULL ORDER BY accepted_at "
                    "DESC,acceptance_id DESC FOR UPDATE"
                ),
                {"site": site_id},
            ).mappings()
        )
        selected: str | None = None
        if mode in {"USER_LIST", "INTERNET_AND_USER_LIST"}:
            selected = next(
                (
                    cast(str, row["acceptance_id"])
                    for row in rows
                    if row["admission_source"]
                    in {"USER_DOMAIN_LIST", "USER_RESEARCH_TARGET"}
                    and row["policy_ref"] == current_list_digest
                ),
                None,
            )
        if selected is None and mode in {"INTERNET", "INTERNET_AND_USER_LIST"}:
            selected = next(
                (
                    cast(str, row["acceptance_id"])
                    for row in rows
                    if row["admission_source"] == "ADVANCE_SCREENING"
                ),
                None,
            )
        connection.execute(
            text(
                "UPDATE deep_acceptance SET "
                "active=coalesce(acceptance_id=:selected,false) "
                "WHERE target_id=:site"
            ),
            {"selected": selected, "site": site_id},
        )
        superseded = sorted(
            set(
                connection.execute(
                    text(
                        "SELECT acceptance_id FROM deep_package WHERE "
                        "target_id=:site AND acceptance_id<>coalesce(:selected,'') "
                        "AND revoked_at IS NULL FOR UPDATE"
                    ),
                    {"selected": selected, "site": site_id},
                ).scalars()
            )
        )
        for acceptance_id in superseded:
            self._revoke_packages(
                connection,
                cast(str, acceptance_id),
                site_id,
                "ADMISSION_SUPERSEDED",
            )
        connection.execute(
            text(
                "UPDATE deep_job SET state='CANCELLED',finished_at=now(),"
                "lease_until=NULL,worker_id=NULL,revision=revision+1 WHERE "
                "target_id=:site "
                "AND acceptance_id<>coalesce(:selected,'') AND state IN "
                "('PENDING','RETRY','RUNNING','REVIEW')"
            ),
            {"selected": selected, "site": site_id},
        )
        if selected is not None:
            self._activate_job(connection, selected, site_id)

    @staticmethod
    def _activate_job(connection: Any, acceptance_id: str, site_id: str) -> None:
        job_id = "deep-screening-job:" + digest(acceptance_id.encode())[7:]
        connection.execute(
            text(
                "INSERT INTO deep_job(job_id,acceptance_id,site_id,target_id,state) "
                "SELECT :job,:acceptance,site_id,target_id,'PENDING' FROM "
                "deep_acceptance "
                "WHERE acceptance_id=:acceptance ON CONFLICT "
                "(acceptance_id) DO UPDATE SET state=CASE WHEN deep_job.state="
                "'CANCELLED' THEN 'PENDING' ELSE deep_job.state END,finished_at=CASE "
                "WHEN deep_job.state='CANCELLED' THEN NULL ELSE deep_job.finished_at "
                "END,decision=CASE WHEN deep_job.state='CANCELLED' THEN NULL ELSE "
                "deep_job.decision END,result=CASE WHEN deep_job.state='CANCELLED' "
                "THEN NULL ELSE deep_job.result END,error_code=CASE WHEN "
                "deep_job.state='CANCELLED' THEN NULL ELSE deep_job.error_code END,"
                "worker_id=CASE WHEN deep_job.state='CANCELLED' THEN NULL ELSE "
                "deep_job.worker_id END,lease_until=CASE WHEN deep_job.state="
                "'CANCELLED' THEN NULL ELSE deep_job.lease_until END,revision=CASE "
                "WHEN deep_job.state='CANCELLED' THEN "
                "deep_job.revision+1 ELSE deep_job.revision END"
            ),
            {"job": job_id, "acceptance": acceptance_id, "site": site_id},
        )
        # A revoked package is immutable and cannot become active again when an
        # admission is selected after a later scope change. Reopen the exact
        # completed positive job so a fresh model or operator decision can
        # create a new package version with honest current provenance.
        connection.execute(
            text(
                "UPDATE deep_job SET state='PENDING',decision=NULL,result=NULL,"
                "error_code=NULL,started_at=NULL,finished_at=NULL,worker_id=NULL,"
                "lease_until=NULL,revision=revision+1 WHERE acceptance_id=:acceptance "
                "AND state='COMPLETED' AND decision='SUITABLE' AND NOT EXISTS "
                "(SELECT 1 FROM deep_package WHERE acceptance_id=:acceptance "
                "AND revoked_at IS NULL)"
            ),
            {"acceptance": acceptance_id},
        )

    def quarantine(self, raw: bytes, reason: str) -> None:
        payload_digest = digest(raw)
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO deep_quarantine(payload_digest,payload,reason) "
                    "VALUES(:digest,:payload,:reason) ON CONFLICT(payload_digest) "
                    "DO UPDATE SET occurrences=deep_quarantine.occurrences+1,"
                    "last_seen_at=now()"
                ),
                {
                    "digest": payload_digest,
                    "payload": raw,
                    "reason": reason[:160],
                },
            )

    def _revoke(
        self,
        connection: Any,
        event_id: str,
        acceptance_id: str,
        site_id: str,
        target_id: str | None = None,
    ) -> None:
        current_target_id = target_id or site_id
        connection.execute(
            text(
                "INSERT INTO deep_revocation(acceptance_id,site_id,target_id,event_id) "
                "VALUES(:acceptance,:site,:target,:event) ON CONFLICT(acceptance_id) "
                "DO NOTHING"
            ),
            {
                "acceptance": acceptance_id,
                "site": site_id,
                "target": current_target_id,
                "event": event_id,
            },
        )
        connection.execute(
            text(
                "UPDATE deep_acceptance SET active=false,revoked_at=now() "
                "WHERE acceptance_id=:acceptance AND site_id=:site"
            ),
            {"acceptance": acceptance_id, "site": site_id},
        )
        connection.execute(
            text(
                "UPDATE deep_job SET state='CANCELLED',finished_at=now(),"
                "lease_until=NULL,worker_id=NULL,revision=revision+1 "
                "WHERE acceptance_id=:acceptance "
                "AND state IN ('PENDING','ENRICHMENT_PENDING','RETRY','RUNNING',"
                "'REVIEW')"
            ),
            {"acceptance": acceptance_id},
        )
        admission_source = connection.execute(
            text(
                "SELECT admission_source FROM deep_acceptance "
                "WHERE acceptance_id=:acceptance"
            ),
            {"acceptance": acceptance_id},
        ).scalar_one_or_none()
        self._revoke_packages(
            connection,
            acceptance_id,
            current_target_id,
            (
                "USER_LIST_OVERRIDE_REVOKED"
                if admission_source in {"USER_DOMAIN_LIST", "USER_RESEARCH_TARGET"}
                else "UPSTREAM_ADMISSION_REVOKED"
            ),
        )

    @staticmethod
    def _revoke_packages(
        connection: Any,
        acceptance_id: str,
        site_id: str,
        reason: str,
    ) -> None:
        packages = connection.execute(
            text(
                "SELECT package_id,package_version,policy_ref,event_type,site_id,"
                "target_id FROM "
                "deep_package "
                "WHERE acceptance_id=:acceptance AND revoked_at IS NULL FOR UPDATE"
            ),
            {"acceptance": acceptance_id},
        ).mappings()
        for package in packages:
            published_type = cast(str, package["event_type"])
            if published_type == PACKAGE_TYPE:
                revoked_type = PACKAGE_REVOKED_TYPE
                revoked_topic = PACKAGE_REVOKED_TOPIC
                contract_version = "5.0.0"
            elif published_type == PACKAGE_V4_TYPE:
                revoked_type = PACKAGE_V4_REVOKED_TYPE
                revoked_topic = PACKAGE_V4_REVOKED_TOPIC
                contract_version = "4.0.0"
            elif published_type == PACKAGE_V3_TYPE:
                revoked_type = PACKAGE_V3_REVOKED_TYPE
                revoked_topic = PACKAGE_V3_REVOKED_TOPIC
                contract_version = "3.0.0"
            elif published_type == PACKAGE_V2_TYPE:
                revoked_type = PACKAGE_V2_REVOKED_TYPE
                revoked_topic = PACKAGE_V2_REVOKED_TOPIC
                contract_version = "2.0.0"
            elif published_type == PACKAGE_V1_TYPE:
                revoked_type = PACKAGE_V1_REVOKED_TYPE
                revoked_topic = PACKAGE_V1_REVOKED_TOPIC
                contract_version = "1.0.0"
            else:
                raise ValueError("DSS_PACKAGE_EVENT_TYPE_INVALID")
            data: dict[str, object] = {
                "recorded_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "schema_version": contract_version,
                "provenance": {
                    "owner_context": "DEEP_SCREENING",
                    "producer_id": "deep-screening-outbox",
                    "producer_version": contract_version,
                    "input_refs": [],
                },
                "revocation_id": "sensor-surface-revocation:"
                + digest(f"{package['package_id']}\0{acceptance_id}".encode())[7:],
                "package_id": package["package_id"],
                "package_version": package["package_version"],
            }
            partition_key = cast(str, package["site_id"])
            if published_type in {PACKAGE_TYPE, PACKAGE_V4_TYPE}:
                partition_key = cast(str, package["target_id"])
                data.update(
                    target_id=package["target_id"],
                    origin_id=package["site_id"],
                    admission_id=acceptance_id,
                    scope_ref=package["policy_ref"],
                    reason=reason,
                )
            elif published_type == PACKAGE_V1_TYPE:
                data["site_id"] = package["site_id"]
                data.update(
                    acceptance_id=acceptance_id,
                    policy_ref=package["policy_ref"],
                    reason="UPSTREAM_ACCEPTANCE_REVOKED",
                )
            else:
                data["site_id"] = package["site_id"]
                data.update(
                    admission_id=acceptance_id,
                    scope_ref=package["policy_ref"],
                    reason=reason,
                )
            payload = cloud_event(revoked_type, partition_key, data)
            event_id = cast(str, json.loads(payload)["id"])
            connection.execute(
                text(
                    "INSERT INTO deep_outbox(event_id,topic,partition_key,payload) "
                    "VALUES(:id,:topic,:key,:payload) ON CONFLICT DO NOTHING"
                ),
                {
                    "id": event_id,
                    "topic": revoked_topic,
                    "key": partition_key,
                    "payload": payload,
                },
            )
            connection.execute(
                text(
                    "UPDATE deep_package SET revoked_at=now(),revocation_event_id=:id "
                    "WHERE package_id=:package"
                ),
                {"id": event_id, "package": package["package_id"]},
            )

    def claim(
        self,
        worker_id: str,
        *,
        target_job_id: str | None = None,
        step_id: str | None = None,
        require_subject: bool = False,
    ) -> Lease | None:
        if step_id is None:
            compute_journal.hold_expired(self.engine)
        with self.engine.begin() as connection:
            state = connection.execute(
                text(
                    "SELECT desired_state FROM deep_process_control "
                    "WHERE role='worker' FOR UPDATE"
                )
            ).scalar_one()
            if step_id is None:
                if target_job_id is not None or state != "RUNNING":
                    return None
                if connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_single_step WHERE "
                        "state='RUNNING')"
                    )
                ).scalar_one():
                    return None
            elif (
                state != "PAUSED"
                or target_job_id is None
                or not connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_single_step WHERE "
                        "request_id=:step AND job_id=:job AND state='RUNNING')"
                    ),
                    {"step": step_id, "job": target_job_id},
                ).scalar_one()
            ):
                return None
            row = (
                connection.execute(
                    text(
                        "SELECT j.job_id,j.acceptance_id,j.site_id,j.target_id,"
                        "j.attempt,a.site_url,a.target_url,a.target_kind,a.policy_ref,"
                        "a.source_job_id,"
                        "a.admission_source,a.source_event_id,"
                        "a.source_reference_id,a.override_previous_stages,"
                        "guidance.decision_id,guidance.payload guidance_payload,"
                        "user_binding.policy_ref effective_policy_ref FROM "
                        "deep_job j JOIN deep_acceptance a USING(acceptance_id) "
                        "LEFT JOIN deep_user_policy_step user_step ON "
                        "user_step.request_id=CAST(:step AS uuid) "
                        "AND user_step.job_id=j.job_id "
                        "LEFT JOIN deep_user_policy_binding user_binding ON "
                        "user_binding.job_id=user_step.job_id "
                        "AND user_binding.binding_digest=user_step.binding_digest "
                        "AND user_binding.acceptance_id=a.acceptance_id "
                        "AND user_binding.target_id=j.target_id "
                        "AND user_binding.target_url=a.target_url "
                        "AND user_binding.source_scope_ref=a.policy_ref "
                        "AND user_step.request_digest=(SELECT request_digest "
                        "FROM deep_single_step WHERE request_id=CAST(:step AS uuid) "
                        "AND job_id=j.job_id AND state='RUNNING') "
                        "LEFT JOIN LATERAL (SELECT og.decision_id,og.payload FROM "
                        "deep_operator_guidance og WHERE og.job_id=j.job_id ORDER BY "
                        "og.guidance_version DESC LIMIT 1) guidance ON true "
                        "WHERE a.active "
                        "AND (NOT :require_subject OR ("
                        "EXISTS(SELECT 1 FROM deep_policy_context pc "
                        "WHERE pc.policy_ref=coalesce(user_binding.policy_ref,"
                        "a.policy_ref)) AND NOT EXISTS("
                        "SELECT 1 FROM deep_policy_context_conflict pc "
                        "WHERE pc.policy_ref=coalesce(user_binding.policy_ref,"
                        "a.policy_ref)))) "
                        "AND (CAST(:target AS text) IS NULL OR j.job_id=:target) "
                        "AND (CAST(:step AS text) IS NULL OR "
                        "((a.admission_source='ADVANCE_SCREENING' "
                        "AND NOT a.override_previous_stages "
                        "AND guidance.decision_id IS NULL "
                        "AND user_step.request_id IS NULL) OR ("
                        "a.admission_source IN ('USER_DOMAIN_LIST',"
                        "'USER_RESEARCH_TARGET') AND a.override_previous_stages "
                        "AND guidance.decision_id IS NULL "
                        "AND user_binding.job_id IS NOT NULL "
                        "AND :worker='single-step:' || CAST(:step AS text) "
                        "AND EXISTS(SELECT 1 FROM deep_publication_review review "
                        "WHERE review.step_request_id=CAST(:step AS uuid) "
                        "AND review.job_id=j.job_id "
                        "AND review.state='AWAITING_RESULT') "
                        "AND EXISTS(SELECT 1 FROM deep_scope_state scope "
                        "WHERE scope.scope_id='discovery' AND scope.mode IN "
                        "('USER_LIST','INTERNET_AND_USER_LIST') "
                        "AND scope.list_digest=a.policy_ref) "
                        "AND EXISTS(SELECT 1 FROM deep_policy_context pc "
                        "WHERE pc.policy_ref=user_binding.policy_ref "
                        "AND pc.publication_id=user_binding.publication_id "
                        "AND pc.snapshot_digest=user_binding.snapshot_digest) "
                        "AND NOT EXISTS(SELECT 1 FROM deep_policy_context_conflict "
                        "pc WHERE pc.policy_ref=user_binding.policy_ref)))) "
                        "AND NOT EXISTS(SELECT 1 FROM "
                        "deep_compute_submission s WHERE s.job_id=j.job_id "
                        "AND s.state IN ('SENDING','RECEIVED','UNKNOWN')) "
                        "AND (j.state IN "
                        "('PENDING','ENRICHMENT_PENDING','RETRY') OR "
                        "(CAST(:step AS text) IS NULL AND j.state='RUNNING' AND "
                        "j.lease_until<now())) "
                        "ORDER BY j.created_at,j.job_id FOR UPDATE OF j "
                        "SKIP LOCKED LIMIT 1"
                    ),
                    {
                        "target": target_job_id,
                        "step": step_id,
                        "worker": worker_id,
                        "require_subject": require_subject,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            attempt = cast(int, row["attempt"]) + 1
            connection.execute(
                text(
                    "UPDATE deep_job SET state='RUNNING',attempt=:attempt,"
                    "worker_id=:worker,lease_until=now()+interval '300 seconds',"
                    "started_at=coalesce(started_at,now()),error_code=NULL "
                    "WHERE job_id=:job"
                ),
                {"attempt": attempt, "worker": worker_id, "job": row["job_id"]},
            )
            return Lease(
                job_id=cast(str, row["job_id"]),
                acceptance_id=cast(str, row["acceptance_id"]),
                site_id=cast(str, row["site_id"]),
                site_url=cast(str, row["site_url"]),
                target_id=cast(str, row["target_id"]),
                target_url=cast(str, row["target_url"]),
                target_kind=cast(str, row["target_kind"]),
                policy_ref=cast(str, row["policy_ref"]),
                source_job_id=cast(str, row["source_job_id"]),
                admission_source=cast(str, row["admission_source"]),
                source_event_id=cast(str, row["source_event_id"]),
                source_reference_id=cast(str, row["source_reference_id"]),
                override_previous_stages=cast(bool, row["override_previous_stages"]),
                attempt=attempt,
                worker_id=worker_id,
                selection_source=(
                    "OPERATOR" if row["decision_id"] is not None else "MODEL"
                ),
                selection_id=(
                    cast(str, row["decision_id"])
                    if row["decision_id"] is not None
                    else None
                ),
                operator_guidance=(
                    cast(dict[str, object], row["guidance_payload"])
                    if row["guidance_payload"] is not None
                    else None
                ),
                effective_policy_ref=cast(str | None, row["effective_policy_ref"]),
            )

    def save_document(self, lease: Lease, document: Document, kind: str) -> str:
        with self.engine.begin() as connection:
            return save_document_snapshot(connection, lease, document, kind)

    def complete(
        self,
        lease: Lease,
        result: dict[str, object],
        *,
        coverage: dict[str, object],
        model_release_digest: str,
        instruction_digest: str,
        execution_evidence: dict[str, object] | None = None,
        research_batch_ordinal: int | None = None,
    ) -> None:
        with self.engine.begin() as connection:
            locked = connection.execute(
                text(
                    "SELECT state FROM deep_job WHERE job_id=:job AND attempt=:attempt "
                    "AND worker_id=:worker AND state='RUNNING' AND lease_until>=now() "
                    "FOR UPDATE"
                ),
                {
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "worker": lease.worker_id,
                },
            ).scalar_one_or_none()
            active = connection.execute(
                text(
                    "SELECT active FROM deep_acceptance WHERE acceptance_id=:acceptance"
                ),
                {"acceptance": lease.acceptance_id},
            ).scalar_one()
            if locked is None or not active:
                raise ValueError("DSS_WORK_LEASE_LOST")
            if lease.effective_policy_ref is not None:
                from .user_policy_binding import read_user_policy_binding

                binding = read_user_policy_binding(connection, lease.job_id)
                if binding is None or any(
                    binding[key] != value
                    for key, value in {
                        "acceptance_id": lease.acceptance_id,
                        "target_id": lease.target_id,
                        "target_url": lease.target_url,
                        "source_scope_ref": lease.policy_ref,
                        "policy_ref": lease.effective_policy_ref,
                    }.items()
                ):
                    raise ValueError("DSS_USER_POLICY_BINDING_CONFLICT")
                authorized_review = connection.execute(
                    text(
                        "SELECT review.review_id FROM deep_user_policy_step user_step "
                        "JOIN deep_single_step step ON step.request_id="
                        "user_step.request_id AND step.job_id=user_step.job_id "
                        "AND step.request_digest=user_step.request_digest "
                        "AND step.state='RUNNING' "
                        "JOIN deep_publication_review review ON "
                        "review.step_request_id=user_step.request_id "
                        "AND review.job_id=user_step.job_id "
                        "AND review.state='AWAITING_RESULT' "
                        "WHERE user_step.job_id=:job "
                        "AND user_step.binding_digest=:binding "
                        "AND :worker='single-step:' || "
                        "CAST(user_step.request_id AS text) FOR UPDATE OF review"
                    ),
                    {
                        "job": lease.job_id,
                        "binding": binding["binding_digest"],
                        "worker": lease.worker_id,
                    },
                ).scalar_one_or_none()
                if authorized_review is None:
                    raise ValueError("DSS_USER_POLICY_STEP_NOT_AUTHORIZED")
            if (
                execution_evidence is not None
                and connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM deep_policy_context_conflict "
                        "WHERE policy_ref=:policy)"
                    ),
                    {"policy": lease.effective_policy_ref or lease.policy_ref},
                ).scalar_one()
            ):
                raise ValueError("DSS_POLICY_CONTEXT_CONFLICT")
            if research_batch_ordinal is not None:
                from .research_state import ResearchState

                if execution_evidence is None:
                    raise ValueError("DSS_RESEARCH_FINAL_EVIDENCE_REQUIRED")
                ResearchState(self.engine).finalize(
                    connection,
                    lease,
                    batch_ordinal=research_batch_ordinal,
                    task_input=cast(
                        dict[str, object], execution_evidence["task_input"]
                    ),
                    response=cast(
                        dict[str, object], execution_evidence["task_response"]
                    ),
                    result=result,
                )
            compute_journal.completed(connection, lease.job_id, lease.attempt)
            model_verdict = cast(str, result["decision"])
            if lease.selection_source == "OPERATOR" and model_verdict == "UNSUITABLE":
                raise ValueError("DSS_MODEL_CANNOT_OVERRIDE_OPERATOR")
            model_decision_id = (
                "model-decision:"
                + digest(f"{lease.job_id}\0{lease.attempt}".encode())[7:]
            )
            enrichment = {
                "source": "MODEL",
                "decision_id": model_decision_id,
                "release_digest": model_release_digest,
                "instruction_digest": instruction_digest,
                "state": "REVIEW" if model_verdict == "REVIEW" else "COMPLETED",
            }
            if lease.selection_source == "OPERATOR":
                if lease.selection_id is None or lease.operator_guidance is None:
                    raise ValueError("DSS_OPERATOR_GUIDANCE_MISSING")
                guidance = lease.operator_guidance
                selection = {
                    "source": "OPERATOR",
                    "decision_id": lease.selection_id,
                    "verdict": "SUITABLE",
                    "guidance_id": guidance["guidance_id"],
                    "guidance_version": guidance["guidance_version"],
                    "guidance_digest": guidance["guidance_digest"],
                }
                job_decision = "SUITABLE"
            else:
                selection = {
                    "source": "MODEL",
                    "decision_id": model_decision_id,
                    "verdict": model_verdict,
                }
                job_decision = model_verdict
            state = "REVIEW" if model_verdict == "REVIEW" else "COMPLETED"
            job_result = {
                "selection": selection,
                "enrichment": enrichment,
                "candidates": result["candidates"],
                "unknown_scope": result["unknown_scope"],
            }
            if execution_evidence is not None:
                job_result["execution_evidence"] = execution_evidence
            connection.execute(
                text(
                    "UPDATE deep_job SET state=:state,decision=:decision,"
                    "result=CAST(:result AS jsonb),finished_at=CASE WHEN "
                    ":state='COMPLETED' THEN now() ELSE NULL END,"
                    "lease_until=NULL,worker_id=NULL,revision=revision+1 "
                    "WHERE job_id=:job"
                ),
                {
                    "state": state,
                    "decision": job_decision,
                    "result": encode(job_result).decode(),
                    "job": lease.job_id,
                },
            )
            if model_verdict != "SUITABLE":
                bind_publication_review(connection, lease.worker_id, lease.job_id)
                return
            candidates = cast(list[dict[str, object]], result["candidates"])
            package_version = connection.execute(
                text(
                    "SELECT coalesce(max(package_version),0)+1 FROM deep_package "
                    "WHERE target_id=:target"
                ),
                {"target": lease.target_id},
            ).scalar_one()
            package_id = (
                "sensor-surface-package:"
                + digest(
                    (
                        f"{lease.target_id}\0{package_version}\0{lease.acceptance_id}"
                    ).encode()
                )[7:]
            )
            wire_candidates = [
                {key: value for key, value in candidate.items() if key != "position"}
                for candidate in candidates
            ]
            admission = {
                "source": (
                    "USER_RESEARCH_TARGET"
                    if lease.admission_source
                    in {"USER_DOMAIN_LIST", "USER_RESEARCH_TARGET"}
                    else lease.admission_source
                ),
                "admission_id": lease.acceptance_id,
                "source_event_id": lease.source_event_id,
                "source_reference_id": lease.source_reference_id,
                "override_previous_stages": lease.override_previous_stages,
            }
            content_digest = digest(
                encode(
                    {
                        "admission": admission,
                        "selection": selection,
                        "enrichment": enrichment,
                        "candidates": wire_candidates,
                        "coverage": coverage,
                    }
                )
            )
            data: dict[str, object] = {
                "recorded_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "schema_version": "5.0.0",
                "provenance": {
                    "owner_context": "DEEP_SCREENING",
                    "producer_id": "deep-screening-worker",
                    "producer_version": "5.0.0",
                    "input_refs": [
                        cast(str, selection["decision_id"]),
                        enrichment["decision_id"],
                    ],
                },
                "package_id": package_id,
                "package_version": package_version,
                "target_id": lease.target_id,
                "target_url": lease.target_url,
                "target_kind": lease.target_kind,
                "origin_id": lease.site_id,
                "origin_url": lease.site_url,
                "scope_ref": lease.policy_ref,
                "source_job_id": lease.job_id,
                "sensor_suitability": "SUITABLE",
                "admission": admission,
                "selection": selection,
                "enrichment": enrichment,
                "candidates": wire_candidates,
                "coverage": coverage,
                "content_digest": content_digest,
            }
            payload = cloud_event(PACKAGE_TYPE, lease.target_id, data)
            event_id = cast(str, json.loads(payload)["id"])
            connection.execute(
                text(
                    "INSERT INTO deep_package(package_id,package_version,site_id,"
                    "target_id,"
                    "acceptance_id,policy_ref,content_digest,payload,event_type) "
                    "VALUES(:package,:version,:site,:target,:acceptance,:policy,"
                    ":digest,"
                    ":payload,:event_type)"
                ),
                {
                    "package": package_id,
                    "version": package_version,
                    "site": lease.site_id,
                    "target": lease.target_id,
                    "acceptance": lease.acceptance_id,
                    "policy": lease.policy_ref,
                    "digest": content_digest,
                    "payload": payload,
                    "event_type": PACKAGE_TYPE,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO deep_outbox(event_id,topic,partition_key,payload) "
                    "VALUES(:id,:topic,:key,:payload)"
                ),
                {
                    "id": event_id,
                    "topic": PACKAGE_TOPIC,
                    "key": lease.target_id,
                    "payload": payload,
                },
            )

            bind_publication_review(
                connection,
                lease.worker_id,
                lease.job_id,
                package_id,
                event_id,
                payload,
            )

    def fail(self, lease: Lease, code: str) -> None:
        with self.engine.begin() as connection:
            valid = connection.execute(
                text(
                    "SELECT job_id FROM deep_job WHERE job_id=:job "
                    "AND attempt=:attempt AND worker_id=:worker "
                    "AND state='RUNNING' AND lease_until>=now() FOR UPDATE"
                ),
                {
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "worker": lease.worker_id,
                },
            ).scalar_one_or_none()
            if valid is None:
                return
            pending = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_compute_submission "
                    "WHERE job_id=:job "
                    "AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
                ),
                {"job": lease.job_id},
            ).scalar_one()
            connection.execute(
                text(
                    "UPDATE deep_job SET state=CASE WHEN :pending THEN 'REVIEW' "
                    "WHEN failure_count+1<3 THEN 'RETRY' "
                    "ELSE 'FAILED' END,error_code=:code,finished_at=CASE WHEN "
                    "failure_count+1>=3 AND NOT :pending THEN now() ELSE NULL END,"
                    "failure_count=failure_count+CASE WHEN :pending THEN 0 ELSE 1 END,"
                    "lease_until=NULL,"
                    "worker_id=NULL,revision=revision+1 "
                    "WHERE job_id=:job AND attempt=:attempt AND worker_id=:worker "
                    "AND state='RUNNING'"
                ),
                {
                    "code": compute_journal.BLOCKER if pending else code[:120],
                    "pending": pending,
                    "job": lease.job_id,
                    "attempt": lease.attempt,
                    "worker": lease.worker_id,
                },
            )
            if pending:
                connection.execute(
                    text(
                        "UPDATE deep_compute_submission SET state='UNKNOWN',code=:code "
                        "WHERE job_id=:job AND state IN ('SENDING','RECEIVED')"
                    ),
                    {"job": lease.job_id, "code": compute_journal.BLOCKER},
                )

    def operator_decide(
        self,
        job_id: str,
        value: object,
        *,
        expected_revision: int,
        actor_id: str,
        idempotency_key: str,
        dry_run: bool = False,
    ) -> dict[str, object]:
        """Persist a human verdict and optional model guidance without a package."""
        if not actor_id or len(actor_id) > 240 or not idempotency_key:
            raise ValueError("DSS_OPERATOR_IDENTITY_INVALID")
        request = {
            "job_id": job_id,
            "expected_revision": expected_revision,
            "decision": value,
            "actor_id": actor_id,
        }
        request_digest = digest(encode(request))
        with self.engine.begin() as connection:
            if not dry_run:
                previous = (
                    connection.execute(
                        text(
                            "SELECT request_digest,response FROM "
                            "deep_operator_decision WHERE idempotency_key=:key"
                        ),
                        {"key": idempotency_key},
                    )
                    .mappings()
                    .one_or_none()
                )
                if previous is not None:
                    if previous["request_digest"] != request_digest:
                        raise ValueError("DSS_OPERATOR_IDEMPOTENCY_CONFLICT")
                    return cast(dict[str, object], previous["response"])
            row = (
                connection.execute(
                    text(
                        "SELECT j.job_id,j.acceptance_id,j.site_id,j.state,j.revision,"
                        "a.site_url,a.policy_ref,a.active,a.admission_source,"
                        "a.source_event_id,a.source_reference_id,"
                        "a.override_previous_stages FROM deep_job j JOIN "
                        "deep_acceptance a USING(acceptance_id) WHERE j.job_id=:job "
                        "FOR UPDATE OF j"
                    ),
                    {"job": job_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError(job_id)
            if (
                row["revision"] != expected_revision
                or row["state"]
                not in {
                    "PENDING",
                    "ENRICHMENT_PENDING",
                    "RETRY",
                    "REVIEW",
                    "FAILED",
                }
                or not row["active"]
            ):
                raise ValueError("DSS_OPERATOR_DECISION_CONFLICT")
            pending = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_compute_submission "
                    "WHERE job_id=:job AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
                ),
                {"job": job_id},
            ).scalar_one()
            if pending:
                raise ValueError(compute_journal.BLOCKER)
            normalized = validate_operator_output(
                value, site_url=cast(str, row["site_url"])
            )
            if dry_run:
                return {
                    "job_id": job_id,
                    "decision": normalized["decision"],
                    "revision": expected_revision,
                    "package_id": None,
                    "enrichment_state": "NOT_STARTED",
                    "dry_run": True,
                    "validated": True,
                }
            decision_id = "deep-operator-decision:" + str(uuid.uuid4())
            verdict = cast(str, normalized["decision"])
            guidance_id: str | None = None
            guidance_version: int | None = None
            guidance_digest: str | None = None
            if verdict == "SUITABLE":
                guidance_version = cast(
                    int,
                    connection.execute(
                        text(
                            "SELECT coalesce(max(guidance_version),0)+1 FROM "
                            "deep_operator_guidance WHERE job_id=:job"
                        ),
                        {"job": job_id},
                    ).scalar_one(),
                )
                guidance_id = "deep-operator-guidance:" + str(uuid.uuid4())
                guidance_value = cast(dict[str, object], normalized["guidance"])
                guidance_core = {
                    "urls": [
                        {
                            key: item
                            for key, item in cast(dict[str, object], url).items()
                            if key != "position"
                        }
                        for url in cast(list[object], guidance_value["urls"])
                    ],
                    "notes": guidance_value["notes"],
                    "unknown_scope": guidance_value["unknown_scope"],
                }
                guidance_digest = digest(encode(guidance_core))
                guidance_payload = {
                    "guidance_id": guidance_id,
                    "guidance_version": guidance_version,
                    "guidance_digest": guidance_digest,
                    **guidance_core,
                }
                state = "ENRICHMENT_PENDING"
                enrichment_state = "PENDING"
                result = {
                    "selection": {
                        "source": "OPERATOR",
                        "decision_id": decision_id,
                        "verdict": verdict,
                        "guidance_id": guidance_id,
                        "guidance_version": guidance_version,
                        "guidance_digest": guidance_digest,
                        "reason": normalized["reason"],
                    },
                    "enrichment": {"state": enrichment_state},
                }
            else:
                guidance_payload = None
                state = "COMPLETED"
                enrichment_state = "NOT_REQUIRED"
                result = {
                    "selection": {
                        "source": "OPERATOR",
                        "decision_id": decision_id,
                        "verdict": verdict,
                        "reason": normalized["reason"],
                    },
                    "enrichment": {"state": enrichment_state},
                }
            response: dict[str, object] = {
                "decision_id": decision_id,
                "job_id": job_id,
                "decision": verdict,
                "revision": expected_revision + 1,
                "state": state,
                "guidance_id": guidance_id,
                "guidance_version": guidance_version,
                "enrichment_state": enrichment_state,
                "package_id": None,
            }
            connection.execute(
                text(
                    "INSERT INTO deep_operator_decision(decision_id,"
                    "idempotency_key,job_id,expected_revision,action,reason,comment,"
                    "request,request_digest,response,actor_id) VALUES(:decision_id,"
                    ":key,:job,:revision,:action,:reason,:comment,CAST(:request AS "
                    "jsonb),:digest,CAST(:response AS jsonb),:actor)"
                ),
                {
                    "decision_id": decision_id,
                    "key": idempotency_key,
                    "job": job_id,
                    "revision": expected_revision,
                    "action": verdict,
                    "reason": normalized["reason"],
                    "comment": normalized["comment"],
                    "request": encode(request).decode(),
                    "digest": request_digest,
                    "response": encode(response).decode(),
                    "actor": actor_id,
                },
            )
            if guidance_payload is not None:
                connection.execute(
                    text(
                        "INSERT INTO deep_operator_guidance(guidance_id,decision_id,"
                        "job_id,guidance_version,payload,payload_digest) VALUES("
                        ":guidance,:decision,:job,:version,CAST(:payload AS jsonb),"
                        ":digest)"
                    ),
                    {
                        "guidance": guidance_id,
                        "decision": decision_id,
                        "job": job_id,
                        "version": guidance_version,
                        "payload": encode(guidance_payload).decode(),
                        "digest": guidance_digest,
                    },
                )
            connection.execute(
                text(
                    "UPDATE deep_job SET state=:state,decision=:decision,"
                    "result=CAST(:result AS jsonb),finished_at=CASE WHEN "
                    ":state='COMPLETED' THEN now() ELSE NULL END,"
                    "failure_count=CASE WHEN "
                    ":state='ENRICHMENT_PENDING' THEN 0 ELSE failure_count END,"
                    "error_code=NULL,lease_until=NULL,worker_id=NULL,"
                    "revision=revision+1 WHERE job_id=:job"
                ),
                {
                    "state": state,
                    "decision": verdict,
                    "result": encode(result).decode(),
                    "job": job_id,
                },
            )
            return response

    def next_outbox(self) -> dict[str, object] | None:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT o.event_id,o.topic,o.partition_key,o.payload "
                        "FROM deep_outbox o WHERE o.published_at IS NULL "
                        "AND NOT EXISTS(SELECT 1 FROM deep_publication_review r "
                        "WHERE r.event_id=o.event_id AND r.state<>'APPROVED') "
                        "ORDER BY o.created_at,o.event_id "
                        "LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            return dict(row) if row is not None else None

    def mark_published(self, event_id: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE deep_outbox SET published_at=coalesce(published_at,now()) "
                    "WHERE event_id=:id"
                ),
                {"id": event_id},
            )

    def snapshot(self, limit: int = 100) -> Snapshot:
        with self.engine.connect() as connection:
            counts = (
                connection.execute(
                    text(
                        "SELECT count(*) FILTER(WHERE j.state IN "
                        "('PENDING','ENRICHMENT_PENDING','RETRY') "
                        "AND a.active) "
                        "queue_depth,"
                        "count(*) FILTER(WHERE j.state='RUNNING' AND a.active) active,"
                        "count(*) FILTER(WHERE j.state='REVIEW' AND a.active) review,"
                        "count(*) FILTER(WHERE j.state='ENRICHMENT_PENDING' AND "
                        "a.active) enrichment_pending,"
                        "count(*) FILTER(WHERE j.state='FAILED' AND a.active) "
                        "technical_failures,"
                        "count(*) FILTER(WHERE a.active AND j.decision='SUITABLE') "
                        "suitable,"
                        "count(*) FILTER(WHERE j.state='COMPLETED' AND a.active AND "
                        "j.decision='UNSUITABLE') unsuitable,"
                        "count(*) FILTER(WHERE j.state='COMPLETED' AND "
                        "j.finished_at>=now()-interval '1 hour') "
                        "completed_hour,"
                        "count(*) FILTER(WHERE j.state='COMPLETED' AND "
                        "j.finished_at>=now()-interval '24 hours') completed_day "
                        "FROM deep_job j JOIN deep_acceptance a USING(acceptance_id)"
                    )
                )
                .mappings()
                .one()
            )
            received = connection.execute(
                text("SELECT count(*) FROM deep_acceptance WHERE active")
            ).scalar_one()
            user_list_domains = connection.execute(
                text(
                    "SELECT count(*) FROM deep_acceptance "
                    "WHERE active AND admission_source IN "
                    "('USER_DOMAIN_LIST','USER_RESEARCH_TARGET')"
                )
            ).scalar_one()
            packages = (
                connection.execute(
                    text(
                        "SELECT count(DISTINCT p.package_id) packages,"
                        "count(coalesce(point.value,location.value)) locations,"
                        "count(location.value) FILTER(WHERE coalesce(location.value->>"
                        "'content_shape_hint',location.value->>'kind')='SECTION') "
                        "sections,count(location.value) FILTER(WHERE coalesce("
                        "location.value->>'content_shape_hint',location.value->>"
                        "'kind')='PAGE') pages FROM deep_package p LEFT JOIN LATERAL "
                        "jsonb_array_elements(convert_from(p.payload,'UTF8')::jsonb"
                        "->'data'->'locations') location(value) "
                        "ON p.revoked_at IS NULL LEFT JOIN LATERAL "
                        "jsonb_array_elements(convert_from(p.payload,'UTF8')::jsonb"
                        "->'data'->'candidates') candidate(value) ON "
                        "p.revoked_at IS NULL "
                        "LEFT JOIN LATERAL jsonb_array_elements(candidate.value->"
                        "'access_points') point(value) ON true"
                    )
                )
                .mappings()
                .one()
            )
            items = connection.execute(
                text(
                    "SELECT j.job_id,j.acceptance_id,j.site_id,a.site_url,j.target_id,"
                    "a.target_url,a.target_kind,j.state,"
                    "j.decision,j.error_code,j.revision,j.created_at,j.finished_at,"
                    "a.admission_source,a.override_previous_stages,"
                    "j.result->'selection'->>'source' selection_source,"
                    "j.result->'enrichment'->>'state' enrichment_state,"
                    "j.result->>'unknown_scope' review_reason,"
                    "EXISTS(SELECT 1 "
                    "FROM deep_operator_decision od WHERE od.job_id=j.job_id) "
                    "operator_decision FROM "
                    "deep_job j JOIN deep_acceptance a USING(acceptance_id) "
                    "ORDER BY j.created_at DESC "
                    "LIMIT :limit"
                ),
                {"limit": limit},
            ).mappings()
            worker_state, revision = self.desired_state("worker")
            scope = (
                connection.execute(
                    text(
                        "SELECT mode,scope_revision FROM deep_scope_state "
                        "WHERE scope_id='discovery'"
                    )
                )
                .mappings()
                .one()
            )
        return {
            "queue_depth": cast(int, counts["queue_depth"]),
            "active": cast(int, counts["active"]),
            "review": cast(int, counts["review"]),
            "enrichment_pending": cast(int, counts["enrichment_pending"]),
            "technical_failures": cast(int, counts["technical_failures"]),
            "suitable": cast(int, counts["suitable"]),
            "unsuitable": cast(int, counts["unsuitable"]),
            "completed_hour": cast(int, counts["completed_hour"]),
            "completed_day": cast(int, counts["completed_day"]),
            "received": cast(int, received),
            "user_list_domains": cast(int, user_list_domains),
            "packages": cast(int, packages["packages"]),
            "locations": cast(int, packages["locations"]),
            "sections": cast(int, packages["sections"]),
            "pages": cast(int, packages["pages"]),
            "worker_state": worker_state,
            "worker_revision": revision,
            "scope_mode": cast(str, scope["mode"]),
            "scope_revision": cast(int, scope["scope_revision"]),
            "items": [
                {
                    **dict(item),
                    "recorded_at": item["created_at"].isoformat(),
                    "admission_basis": (
                        "USER_DOMAIN_LIST_OVERRIDE"
                        if item["admission_source"]
                        in {"USER_DOMAIN_LIST", "USER_RESEARCH_TARGET"}
                        else "ADVANCE_SCREENING_ACCEPTED"
                    ),
                    "created_at": item["created_at"].isoformat(),
                    "finished_at": (
                        item["finished_at"].isoformat()
                        if item["finished_at"] is not None
                        else None
                    ),
                }
                for item in items
            ],
        }
