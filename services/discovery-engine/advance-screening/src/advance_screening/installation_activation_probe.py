"""Separate control readiness from optional live model verification."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .environment import database_url, require_setting
from .events import object_value
from .installation_plan import Plan
from .installation_snapshot_audit import audit
from .installation_spire import control_descriptor, parameters
from .json_codec import encode
from .model_runtime import ModelUnavailable
from .qwen import QwenScreener
from .qwen_failures import safe_code
from .repository import HEAD, ROLES, TRAINING_HOLD_SQL, Repository


def request(value: dict[str, Any]) -> tuple[Plan, dict[str, Any], str]:
    fields = {"owner", "schema_version", "plan", "database", "stage"}
    if (
        set(value) not in (fields, fields | {"scope"})
        or "scope" in value
        and value["scope"] != "control"
        or value["owner"] != "advance-screening"
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["stage"] not in {"quiesced", "running"}
    ):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_REQUEST_INVALID")
    plan = Plan.model_validate(value["plan"])
    expected = object_value(value["database"])
    raw_control = expected.get("process_control")
    if not isinstance(raw_control, list):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_DATABASE_INVALID")
    control = [object_value(row) for row in cast(list[Any], raw_control)]
    if (
        set(expected) != {"schema_head", "tables", "process_control"}
        or expected["schema_head"] != HEAD
        or len(control) != len(ROLES)
        or {row["role"] for row in control} != set(ROLES)
        or any(
            set(row) != {"role", "desired_state", "revision"}
            or row["desired_state"] not in {"RUNNING", "PAUSED"}
            or type(row["revision"]) is not int
            or row["revision"] < 1
            or row["role"] == "worker"
            and row["desired_state"] != "PAUSED"
            for row in control
        )
    ):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_DATABASE_INVALID")
    return plan, expected, value["stage"]


def verify_schema(repository: Repository) -> None:
    """Use the canonical guard; construction alone never verifies identity."""
    try:
        repository.verify_schema()
    except RuntimeError as error:
        code = {
            "ASC_SCHEMA_NOT_READY": "ASC_INSTALL_RUNTIME_PROBE_SCHEMA_CHANGED",
            "ASC_PROCESS_STATE_INVALID": "ASC_INSTALL_RUNTIME_PROBE_COMMANDS_CHANGED",
        }.get(str(error), "ASC_INSTALL_RUNTIME_PROBE_SCHEMA_NOT_READY")
        raise ValueError(code) from None


def selected(expected: dict[str, Any]) -> tuple[bytes, str] | None:
    """Read the canonical admitted selection, not just the mounted base release."""
    repository = Repository(database_url(), mode="SERVICE")
    try:
        verify_schema(repository)
        with repository.engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout='3s'"))
            control = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT role,desired_state,revision FROM process_control "
                        "ORDER BY role"
                    )
                ).mappings()
            ]
            if control != expected["process_control"]:
                raise ValueError("ASC_INSTALL_RUNTIME_PROBE_COMMANDS_CHANGED")
            row = (
                connection.execute(
                    text(
                        "SELECT release,digest FROM stage_model_selection WHERE slot=1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            return (
                None
                if row is None
                else (encode(object_value(row["release"])), str(row["digest"]))
            )
    finally:
        repository.close()


def run(value: dict[str, Any]) -> dict[str, Any]:
    """No inference, Web read, queue claim, migration or command is performed."""
    plan, expected, stage = request(value)
    deadline = time.monotonic() + 600
    if (
        stage == "quiesced"
        and audit(Path("/run/secrets/database"), deadline=deadline) != expected
    ):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_DATABASE_CHANGED")
    choice = selected(expected)
    model = (
        QwenScreener.selected(*choice)
        if choice is not None
        else QwenScreener(
            Path(require_setting("AELEV_ASC_MODEL_FILE")),
            require_setting("AELEV_ASC_MODEL_DIGEST"),
        )
    )
    if model.client.descriptor != control_descriptor(parameters(plan)):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_CONNECTION_CHANGED")
    connected = "scope" not in value
    if connected:
        # Explicit legacy model verification retains every live identity gate.
        model.ready()
    if selected(expected) != choice:
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_SELECTION_CHANGED")
    if (
        stage == "quiesced"
        and audit(Path("/run/secrets/database"), deadline=deadline) != expected
    ):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_DATABASE_CHANGED")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED",
        "stage": stage,
        "database_sha256": hashlib.sha256(encode(expected)).hexdigest(),
        "bundle_digest": model.bundle_digest,
        "model_sha256": model.release["model_sha256"],
        "engine_sha256": model.release["engine_sha256"],
        "adapter_sha256": model.release.get("adapter_sha256"),
        "model_connection_verified": connected,
        "observed_at": datetime.now(UTC).isoformat(),
        "inference_requested": False,
        "queue_resumed": False,
    }


def initial_database(document: Any) -> tuple[Plan, dict[str, Any]]:
    """Read only the canonical schema, paused queue and training hold."""
    plan = Plan.model_validate(document)
    repository = Repository(database_url(), mode="SERVICE")
    try:
        verify_schema(repository)
        with repository.engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout='3s'"))
            control = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT role,desired_state,revision FROM process_control "
                        "ORDER BY role"
                    )
                ).mappings()
            ]
            if connection.execute(text(TRAINING_HOLD_SQL)).scalar_one():
                raise ValueError("ASC_INSTALL_RUNTIME_PROBE_TRAINING_ACTIVE")
    finally:
        repository.close()
    expected: dict[str, Any] = {
        "schema_head": HEAD,
        "tables": {},
        "process_control": control,
    }
    # Reuse the exact canonical command validation before any bootstrap RPC.
    request(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "database": expected,
            "stage": "running",
        }
    )
    return plan, expected


def initial(value: dict[str, Any]) -> dict[str, Any]:
    """Verify the paused control plane independently of model availability."""
    fields = {"owner", "schema_version", "plan", "stage"}
    if (
        set(value) not in (fields, fields | {"scope"})
        or "scope" in value
        and value["scope"] != "control"
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("stage") != "initial"
    ):
        raise ValueError("ASC_INSTALL_RUNTIME_PROBE_REQUEST_INVALID")
    _, expected = initial_database(value["plan"])
    return run(
        {
            **value,
            "stage": "running",
            "database": expected,
        }
    )


def main() -> None:
    try:
        raw = sys.stdin.buffer.read(131073)
        if len(raw) > 131072:
            raise ValueError("ASC_INSTALL_RUNTIME_PROBE_REQUEST_TOO_LARGE")
        value = object_value(json.loads(raw))
        if value.get("stage") == "bootstrap":
            from .installation_model_bootstrap import probe

            result = probe(value)
        else:
            result = initial(value) if value.get("stage") == "initial" else run(value)
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ModelUnavailable,
        SQLAlchemyError,
    ) as error:
        code = (
            "ASC_INSTALL_MODEL_"
            + safe_code(error).removeprefix("ASC_QWEN_").removeprefix("ASC_MODEL_")
            if isinstance(error, ModelUnavailable)
            else str(error)
        )
        if not re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code):
            code = "ASC_INSTALL_RUNTIME_PROBE_NOT_READY"
        sys.stderr.write(json.dumps({"code": code}) + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
