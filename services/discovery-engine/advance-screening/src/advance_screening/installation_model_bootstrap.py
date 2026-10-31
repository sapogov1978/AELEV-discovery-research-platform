"""Exact first-transfer evidence; a TLS bootstrap is never model readiness."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

FIELDS = {
    "owner",
    "schema_version",
    "source_config_sha256",
    "target_config_sha256",
    "model_sha256",
    "engine_sha256",
    "adapter_sha256",
    "run_id",
    "supervisor_pid",
    "backend_port",
    "observed_at",
    "state",
}


def require(condition: bool) -> None:
    if not condition:
        raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID")


def fresh(value: Any, *, current: bool = True) -> None:
    require(isinstance(value, str))
    try:
        stamp = datetime.fromisoformat(value)
        require(
            stamp.tzinfo is not None
            and (not current or -5 <= (datetime.now(UTC) - stamp).total_seconds() <= 30)
        )
    except (ValueError, TypeError):
        raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID") from None


def source(value: Any, *, current: bool = True) -> dict[str, Any]:
    require(type(value) is dict)
    result = cast(dict[str, Any], value)
    require(
        set(result) == FIELDS
        and result.get("owner") == "advance-screening"
        and type(result.get("schema_version")) is int
        and result["schema_version"] == 1
        and result.get("state") == "READY"
        and all(
            isinstance(result.get(k), str)
            and re.fullmatch(r"[a-f0-9]{64}", result[k]) is not None
            for k in (
                "source_config_sha256",
                "target_config_sha256",
                "model_sha256",
                "engine_sha256",
            )
        )
        and (
            result["adapter_sha256"] is None
            or isinstance(result["adapter_sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", result["adapter_sha256"]) is not None
        )
        and type(result["supervisor_pid"]) is int
        and 0 < result["supervisor_pid"] < 2**31
        and type(result["backend_port"]) is int
        and 1024 <= result["backend_port"] <= 65535
    )
    try:
        require(
            str(uuid.UUID(result["run_id"])) == result["run_id"]
            and uuid.UUID(result["run_id"]).int != 0
        )
    except (ValueError, TypeError, AttributeError):
        raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID") from None
    fresh(result["observed_at"], current=current)
    return dict(result)


def scope(value: Any) -> dict[str, Any]:
    return {k: v for k, v in source(value, current=False).items() if k != "observed_at"}


def probe(value: dict[str, Any]) -> dict[str, Any]:
    from .environment import require_setting
    from .events import object_value
    from .installation_activation_probe import initial_database, selected
    from .installation_spire import control_descriptor, parameters
    from .qwen import QwenScreener

    require(
        set(value) == {"owner", "schema_version", "plan", "stage", "source"}
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("stage") == "bootstrap"
    )
    evidence = source(value["source"])
    plan, expected = initial_database(value["plan"])
    require(plan.compute.backend == "metal")
    choice = selected(expected)
    model = (
        QwenScreener.selected(*choice)
        if choice is not None
        else QwenScreener(
            Path(require_setting("AELEV_ASC_MODEL_FILE")),
            require_setting("AELEV_ASC_MODEL_DIGEST"),
        )
    )
    require(model.client.descriptor == control_descriptor(parameters(plan)))
    require(
        model.release["model_sha256"] == evidence["model_sha256"]
        and model.release["engine_sha256"] == evidence["engine_sha256"]
        and model.release.get("adapter_sha256") == evidence["adapter_sha256"]
    )
    remote = model.client.request("/v1/runtime/bootstrap")
    fresh(remote.get("observed_at"))
    expected_fields = {
        "owner",
        "schema_version",
        "installation_id",
        "node_id",
        "model_digest",
        "engine_digest",
        "backend_port",
        "backend",
        "host_system",
        "weights",
        "observed_at",
        "runtime_ready",
        "inference_requested",
    }
    require(
        set(remote) == expected_fields
        and remote.get("owner") == "advance-screening"
        and type(remote.get("schema_version")) is int
        and remote["schema_version"] == 1
        and remote.get("installation_id") == plan.installation_id
        and remote.get("model_digest") == evidence["model_sha256"]
        and remote.get("engine_digest") == evidence["engine_sha256"]
        and type(remote.get("backend_port")) is int
        and remote["backend_port"] == evidence["backend_port"]
        and remote.get("backend") == "metal"
        and remote.get("host_system") == "Darwin"
        and remote.get("runtime_ready") is False
        and remote.get("inference_requested") is False
    )
    try:
        require(
            str(uuid.UUID(remote["node_id"])) == remote["node_id"]
            and uuid.UUID(remote["node_id"]).int != 0
        )
    except (ValueError, TypeError, AttributeError):
        raise ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID") from None
    lock = object_value(
        json.loads(
            (Path(__file__).resolve().parents[2] / "model-lock.json").read_bytes()
        )
    )
    from .native_weights import projection

    require(remote["weights"] == projection(lock["models"][0]))
    require(selected(expected) == choice)
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_MODEL_BOOTSTRAP_TRANSPORT_VERIFIED",
        "source": evidence,
        "target": remote,
        "bundle_digest": model.bundle_digest,
        "observed_at": datetime.now(UTC).isoformat(),
        "runtime_ready": False,
        "inference_requested": False,
        "queue_resumed": False,
    }
