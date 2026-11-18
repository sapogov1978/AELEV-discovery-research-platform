"""Canonical PostgreSQL state and transactional outbox for Discovery Scope."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, cast

from sqlalchemy import URL, Engine, create_engine, make_url, text
from sqlalchemy.exc import ArgumentError

from .contracts import (
    ADMITTED_TOPIC,
    ADMITTED_TYPE,
    MODE_TOPIC,
    MODE_TYPE,
    REVOKED_TOPIC,
    REVOKED_TYPE,
    base_data,
    cloud_event,
    event_id,
)
from .domain import (
    admission_id,
    digest,
    encode,
    entry_id,
    list_digest,
    normalize_sites,
    origin_url,
    site_id,
    target_id,
    validate_mode,
)

HEAD = "20261029_0002"


def database_url() -> str:
    filename = os.environ.get("AELEV_DSC_DATABASE_URL_FILE", "").strip()
    direct = os.environ.get("AELEV_DSC_DATABASE_URL", "").strip()
    if filename:
        path = Path(filename)
        if not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError("DSC_DATABASE_CREDENTIALS_INVALID")
        try:
            direct = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ValueError("DSC_DATABASE_CREDENTIALS_INVALID") from None
    password_file = os.environ.get("AELEV_DSC_DATABASE_PASSWORD_FILE", "")
    if direct:
        try:
            url = make_url(direct)
        except (ArgumentError, ValueError):
            raise ValueError("DSC_DATABASE_URL_INVALID") from None
    elif password_file:
        with open(password_file, encoding="utf-8") as stream:
            password = stream.read().strip()
        if not password or len(password) > 512:
            raise ValueError("DSC_DATABASE_PASSWORD_INVALID")
        try:
            port = int(os.environ.get("AELEV_DSC_DATABASE_PORT", "5432"))
        except ValueError as error:
            raise ValueError("DSC_DATABASE_PORT_INVALID") from error
        if not 1 <= port <= 65535:
            raise ValueError("DSC_DATABASE_PORT_INVALID")
        query = {"sslmode": os.environ.get("AELEV_DSC_DATABASE_SSLMODE", "prefer")}
        if (
            os.environ.get("AELEV_DSC_ENVIRONMENT", "local") != "local"
            or query["sslmode"] == "verify-full"
        ):
            query["target_session_attrs"] = "read-write"
        for parameter, suffix in (
            ("sslrootcert", "CA_FILE"),
            ("sslcert", "CLIENT_CERT_FILE"),
            ("sslkey", "CLIENT_KEY_FILE"),
        ):
            if value := os.environ.get(f"AELEV_DSC_DATABASE_{suffix}", "").strip():
                query[parameter] = value
        url = URL.create(
            "postgresql+psycopg",
            username=os.environ.get("AELEV_DSC_DATABASE_USER", "discovery_scope"),
            password=password,
            host=os.environ.get("AELEV_DSC_DATABASE_HOST", "discovery-scope-database"),
            port=port,
            database=os.environ.get("AELEV_DSC_DATABASE_NAME", "discovery_scope"),
            query=query,
        )
    else:
        raise ValueError("DSC_DATABASE_URL_INVALID")
    if url.drivername != "postgresql+psycopg":
        raise ValueError("DSC_DATABASE_URL_INVALID")
    if filename:
        if url.username != os.environ.get(
            "AELEV_DSC_DATABASE_USER", "discovery_scope"
        ) or url.database != os.environ.get(
            "AELEV_DSC_DATABASE_NAME", "discovery_scope"
        ):
            raise ValueError("DSC_DATABASE_URL_INVALID")
        if url.query.get("target_session_attrs") != "read-write":
            raise ValueError("DSC_DATABASE_WRITER_SELECTION_REQUIRED")
    if (
        filename
        or os.environ.get("AELEV_DSC_ENVIRONMENT", "local") != "local"
        or url.query.get("sslmode") == "verify-full"
    ):
        if url.query.get("sslmode") != "verify-full" or not (
            url.host or url.query.get("host")
        ):
            raise ValueError("DSC_DATABASE_TLS_REQUIRED")
        for parameter in ("sslrootcert", "sslcert", "sslkey"):
            value = url.query.get(parameter)
            if not isinstance(value, str) or not value or not Path(value).is_file():
                raise ValueError("DSC_DATABASE_TLS_FILE_INVALID")
            if (
                parameter == "sslkey"
                and stat.S_IMODE(Path(value).stat().st_mode) & 0o077
            ):
                raise ValueError("DSC_DATABASE_TLS_KEY_EXPOSED")
    return url.render_as_string(hide_password=False)


class Repository:
    def __init__(self, url: str) -> None:
        self.engine: Engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            hide_parameters=True,
        )

    def verify_schema(self) -> None:
        with self.engine.connect() as connection:
            identity = connection.execute(
                text("SELECT owner,schema_version FROM scope_identity")
            ).one()
            head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        if identity != ("discovery-scope", 2) or head != HEAD:
            raise RuntimeError("DSC_SCHEMA_NOT_READY")

    def snapshot(self) -> dict[str, object]:
        with self.engine.connect() as connection:
            state = (
                connection.execute(
                    text(
                        "SELECT scope_revision,mode,list_version,list_digest,"
                        "updated_at FROM scope_state WHERE scope_id='discovery'"
                    )
                )
                .mappings()
                .one()
            )
            entries = list(
                connection.execute(
                    text(
                        "SELECT entry_id,admission_id,target_id,target_url,origin_id,"
                        "origin_url,target_kind,site_id,site_url,list_version,"
                        "created_at FROM scope_list_entry WHERE active ORDER BY "
                        "target_url"
                    )
                ).mappings()
            )
            unpublished = connection.execute(
                text("SELECT count(*) FROM scope_outbox WHERE published_at IS NULL")
            ).scalar_one()
            pending_active_entries = connection.execute(
                text(
                    "SELECT count(DISTINCT entry.target_id) FROM scope_list_entry "
                    "entry JOIN scope_outbox pending ON pending.partition_key="
                    "entry.target_id "
                    "AND pending.topic=:topic AND pending.published_at IS NULL "
                    "WHERE entry.active"
                ),
                {"topic": ADMITTED_TOPIC},
            ).scalar_one()
        return {
            "owner": "discovery-scope",
            "scope_id": "discovery",
            "revision": state["scope_revision"],
            "mode": state["mode"],
            "list_version": state["list_version"],
            "list_digest": state["list_digest"],
            "updated_at": state["updated_at"].isoformat(),
            "entries": [
                {
                    **dict(entry),
                    "created_at": entry["created_at"].isoformat(),
                }
                for entry in entries
            ],
            "entry_count": len(entries),
            "delivered_entries": max(0, len(entries) - pending_active_entries),
            "unpublished_events": unpublished,
        }

    def replace(
        self,
        value: object,
        *,
        actor_id: str,
        idempotency_key: str,
    ) -> dict[str, object]:
        if not isinstance(value, dict):
            raise ValueError("DSC_COMMAND_INVALID")
        command = cast(dict[str, object], value)
        mode = validate_mode(command.get("mode"))
        raw_targets = command.get("targets", command.get("domains"))
        sites = normalize_sites(raw_targets)
        expected = command.get("expected_revision")
        rationale = command.get("rationale")
        if (
            not isinstance(expected, int)
            or isinstance(expected, bool)
            or expected < 0
            or not isinstance(rationale, str)
            or not rationale.strip()
            or len(rationale) > 1000
            or not actor_id
            or len(actor_id) > 240
            or not idempotency_key
            or len(idempotency_key) > 200
        ):
            raise ValueError("DSC_COMMAND_INVALID")
        request: dict[str, object] = {
            "mode": mode,
            "targets": list(sites),
            "expected_revision": expected,
            "rationale": rationale.strip(),
            "actor_id": actor_id,
        }
        request_digest = digest(encode(request))
        with self.engine.begin() as connection:
            prior = (
                connection.execute(
                    text(
                        "SELECT request_digest,response FROM scope_command WHERE "
                        "actor_id=:actor AND idempotency_key=:key"
                    ),
                    {"actor": actor_id, "key": idempotency_key},
                )
                .mappings()
                .one_or_none()
            )
            if prior is not None:
                if prior["request_digest"] != request_digest:
                    raise ValueError("DSC_IDEMPOTENCY_CONFLICT")
                return cast(dict[str, object], prior["response"])
            state = (
                connection.execute(
                    text(
                        "SELECT scope_revision,mode,list_version,list_digest,"
                        "contract_version FROM "
                        "scope_state WHERE scope_id='discovery' FOR UPDATE"
                    )
                )
                .mappings()
                .one()
            )
            if state["scope_revision"] != expected:
                raise ValueError("DSC_REVISION_CONFLICT")
            next_digest = list_digest(sites)
            changed = (
                mode != state["mode"]
                or next_digest != state["list_digest"]
                or state["contract_version"] != 2
            )
            if not changed:
                response: dict[str, object] = {
                    "revision": state["scope_revision"],
                    "mode": state["mode"],
                    "list_version": state["list_version"],
                    "list_digest": state["list_digest"],
                    "entry_count": len(sites),
                    "changed": False,
                }
                self._record_command(
                    connection,
                    actor_id,
                    idempotency_key,
                    request_digest,
                    request,
                    response,
                )
                return response
            revision = cast(int, state["scope_revision"]) + 1
            list_changed = (
                next_digest != state["list_digest"] or state["contract_version"] != 2
            )
            list_version = cast(int, state["list_version"]) + int(list_changed)
            if list_changed:
                self._replace_entries(
                    connection,
                    sites,
                    revision=revision,
                    list_version=list_version,
                    next_digest=next_digest,
                )
            connection.execute(
                text(
                    "UPDATE scope_state SET scope_revision=:revision,mode=:mode,"
                    "list_version=:version,list_digest=:digest,updated_at=now() "
                    ",contract_version=2 "
                    "WHERE scope_id='discovery'"
                ),
                {
                    "revision": revision,
                    "mode": mode,
                    "version": list_version,
                    "digest": next_digest,
                },
            )
            mode_data = {
                **base_data(
                    {
                        "scope_revision": revision,
                        "actor_id": actor_id,
                        "rationale": rationale.strip(),
                    }
                ),
                "scope_id": "discovery",
                "scope_revision": revision,
                "mode": mode,
                "list_version": list_version,
                "list_digest": next_digest,
                "entry_count": len(sites),
            }
            self._enqueue(
                connection,
                MODE_TOPIC,
                "discovery",
                cloud_event(MODE_TYPE, "discovery", mode_data),
            )
            response: dict[str, object] = {
                "revision": revision,
                "mode": mode,
                "list_version": list_version,
                "list_digest": next_digest,
                "entry_count": len(sites),
                "changed": True,
            }
            self._record_command(
                connection,
                actor_id,
                idempotency_key,
                request_digest,
                request,
                response,
            )
            return response

    def _replace_entries(
        self,
        connection: Any,
        sites: tuple[str, ...],
        *,
        revision: int,
        list_version: int,
        next_digest: str,
    ) -> None:
        previous = list(
            connection.execute(
                text(
                    "SELECT admission_id,entry_id,target_id,target_url,origin_id,"
                    "origin_url,target_kind,site_id,site_url,list_version,list_digest "
                    "FROM scope_list_entry WHERE active FOR UPDATE"
                )
            ).mappings()
        )
        for entry in previous:
            data = {
                **base_data(
                    {
                        "scope_revision": revision,
                        "admission_id": entry["admission_id"],
                    }
                ),
                "revocation_id": "user-research-target-revocation:"
                + digest(f"{entry['admission_id']}\0{revision}".encode())[7:],
                "admission_id": entry["admission_id"],
                "entry_id": entry["entry_id"],
                "scope_revision": revision,
                "list_version": entry["list_version"],
                "list_digest": entry["list_digest"],
                "target_id": entry["target_id"],
                "origin_id": entry["origin_id"],
                "reason": "LIST_REPLACED",
            }
            self._enqueue(
                connection,
                REVOKED_TOPIC,
                cast(str, entry["target_id"]),
                cloud_event(REVOKED_TYPE, cast(str, entry["target_id"]), data),
            )
        connection.execute(
            text(
                "UPDATE scope_list_entry SET active=false,revoked_at=now() WHERE active"
            )
        )
        for target_url in sites:
            current_origin_url = origin_url(target_url)
            current_site_id = site_id(target_url)
            current_target_id = target_id(target_url)
            current_admission_id = admission_id(target_url, list_version)
            current_entry_id = entry_id(target_url)
            target_kind = "ORIGIN" if target_url == current_origin_url else "EXACT_URL"
            connection.execute(
                text(
                    "INSERT INTO scope_list_entry(admission_id,entry_id,list_version,"
                    "list_digest,site_id,site_url,target_id,target_url,origin_id,"
                    "origin_url,target_kind,active) VALUES(:admission,:entry,"
                    ":version,:digest,:site,:origin_url,:target,:target_url,:site,"
                    ":origin_url,:kind,true)"
                ),
                {
                    "admission": current_admission_id,
                    "entry": current_entry_id,
                    "version": list_version,
                    "digest": next_digest,
                    "site": current_site_id,
                    "origin_url": current_origin_url,
                    "target": current_target_id,
                    "target_url": target_url,
                    "kind": target_kind,
                },
            )
            data = {
                **base_data(
                    {
                        "scope_revision": revision,
                        "admission_id": current_admission_id,
                    }
                ),
                "admission_id": current_admission_id,
                "entry_id": current_entry_id,
                "scope_revision": revision,
                "list_version": list_version,
                "list_digest": next_digest,
                "target_id": current_target_id,
                "target_url": target_url,
                "origin_id": current_site_id,
                "origin_url": current_origin_url,
                "target_kind": target_kind,
                "override_previous_stages": True,
            }
            self._enqueue(
                connection,
                ADMITTED_TOPIC,
                current_target_id,
                cloud_event(ADMITTED_TYPE, current_target_id, data),
            )

    @staticmethod
    def _enqueue(connection: Any, topic: str, key: str, payload: bytes) -> None:
        connection.execute(
            text(
                "INSERT INTO scope_outbox(event_id,topic,partition_key,payload) "
                "VALUES(:id,:topic,:key,:payload) ON CONFLICT DO NOTHING"
            ),
            {"id": event_id(payload), "topic": topic, "key": key, "payload": payload},
        )

    @staticmethod
    def _record_command(
        connection: Any,
        actor_id: str,
        idempotency_key: str,
        request_digest: str,
        request: dict[str, object],
        response: dict[str, object],
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO scope_command(actor_id,idempotency_key,request_digest,"
                "request,response) VALUES(:actor,:key,:digest,CAST(:request AS jsonb),"
                "CAST(:response AS jsonb))"
            ),
            {
                "actor": actor_id,
                "key": idempotency_key,
                "digest": request_digest,
                "request": encode(request).decode(),
                "response": encode(response).decode(),
            },
        )

    def next_outbox(self) -> dict[str, object] | None:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT event_id,topic,partition_key,payload FROM "
                        "scope_outbox WHERE published_at IS NULL ORDER BY "
                        "created_at,event_id LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            return dict(row) if row is not None else None

    def mark_published(self, current_event_id: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE scope_outbox SET published_at=coalesce(published_at,now()) "
                    "WHERE event_id=:id"
                ),
                {"id": current_event_id},
            )

    def heartbeat(self, role: str) -> None:
        if role != "outbox":
            raise ValueError("DSC_PROCESS_ROLE_INVALID")
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO scope_process_heartbeat(role,observed_at) "
                    "VALUES(:role,now()) ON CONFLICT(role) DO UPDATE SET "
                    "observed_at=now()"
                ),
                {"role": role},
            )

    def process_state(self) -> dict[str, str]:
        with self.engine.connect() as connection:
            fresh = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM scope_process_heartbeat WHERE "
                    "role='outbox' AND observed_at>=now()-interval '30 seconds')"
                )
            ).scalar_one()
        return {"outbox": "ONLINE" if fresh else "OFFLINE"}
