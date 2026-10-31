"""Bootstrap proves transport and pinned bytes, never runtime readiness."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_installation_activation_probe import fixture as runtime_fixture

from advance_screening import installation_activation_probe as activation
from advance_screening import installation_model_bootstrap as bootstrap
from advance_screening.installation_plan import Plan
from advance_screening.native_weights import projection
from advance_screening.qwen import ModelClient

fixture = runtime_fixture


def evidence() -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "source_config_sha256": "a" * 64,
        "target_config_sha256": "b" * 64,
        "model_sha256": "c" * 64,
        "engine_sha256": "d" * 64,
        "adapter_sha256": None,
        "run_id": str(uuid4()),
        "supervisor_pid": 1234,
        "backend_port": 18189,
        "observed_at": datetime.now(UTC).isoformat(),
        "state": "READY",
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("source_config_sha256", "other"),
        ("target_config_sha256", "A" * 64),
        ("supervisor_pid", True),
        ("backend_port", 65536),
        ("run_id", str(uuid4()).upper()),
        ("run_id", "00000000-0000-0000-0000-000000000000"),
        ("adapter_sha256", "unknown"),
        ("state", "BLOCKED_MEMORY"),
        ("observed_at", datetime.now(UTC).replace(tzinfo=None).isoformat()),
        ("observed_at", (datetime.now(UTC) - timedelta(seconds=31)).isoformat()),
        ("observed_at", (datetime.now(UTC) + timedelta(seconds=6)).isoformat()),
    ],
)
def test_source_requires_exact_fresh_ready_observation(field: str, value: Any) -> None:
    source = {**evidence(), field: value}
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        bootstrap.source(source)


def test_refresh_changes_only_observation_not_frozen_scope() -> None:
    first = evidence()
    assert bootstrap.scope(first) == bootstrap.scope(
        {**first, "observed_at": "2000-01-01T00:00:00+00:00"}
    )
    assert bootstrap.scope(first) != bootstrap.scope({**first, "run_id": str(uuid4())})
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        bootstrap.source({**first, "secret": "not-allowed"})


@pytest.fixture
def configured(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    raw = json.loads(fixture["release"])
    raw["engine_sha256"] = "d" * 64
    fixture["model"].write_text(json.dumps(raw))
    from advance_screening.events import digest

    monkeypatch.setenv("AELEV_ASC_MODEL_DIGEST", digest(fixture["model"].read_bytes()))
    value = copy.deepcopy(fixture["value"])
    value["plan"]["compute"]["backend"] = "metal"
    plan = Plan.model_validate(value["plan"])
    database = Mock(return_value=(plan, value["database"]))
    monkeypatch.setattr(activation, "initial_database", database)
    source = {**evidence(), "model_sha256": raw["model_sha256"]}
    lock = json.loads(
        (Path(__file__).resolve().parents[1] / "model-lock.json").read_bytes()
    )
    target = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "node_id": str(uuid4()),
        "model_digest": source["model_sha256"],
        "engine_digest": source["engine_sha256"],
        "backend_port": source["backend_port"],
        "backend": "metal",
        "host_system": "Darwin",
        "weights": projection(lock["models"][0]),
        "observed_at": datetime.now(UTC).isoformat(),
        "runtime_ready": False,
        "inference_requested": False,
    }
    transport = Mock(return_value=target)
    monkeypatch.setattr(ModelClient, "request", transport)
    return {
        "value": {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "stage": "bootstrap",
            "source": source,
        },
        "transport": transport,
        "target": target,
        "database": database,
        "selected": fixture["selected"],
    }


def test_bootstrap_never_queries_backend_or_claims_model_readiness(
    configured: dict[str, Any],
) -> None:
    result = bootstrap.probe(configured["value"])
    assert result["code"] == "ASC_INSTALL_MODEL_BOOTSTRAP_TRANSPORT_VERIFIED"
    assert (
        result["runtime_ready"]
        is result["inference_requested"]
        is result["queue_resumed"]
        is False
    )
    configured["transport"].assert_called_once_with("/v1/runtime/bootstrap")
    assert configured["selected"].call_count == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("installation_id", "other"),
        ("node_id", "bad"),
        ("schema_version", True),
        ("engine_digest", "f" * 64),
        ("backend_port", 18188),
        ("backend", "cpu"),
        ("host_system", "Linux"),
        ("runtime_ready", True),
        ("inference_requested", True),
        ("observed_at", "2000-01-01T00:00:00+00:00"),
        ("weights", {}),
    ],
)
def test_bootstrap_refuses_drift_and_stale_or_misleading_target(
    configured: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    configured["target"][field] = value
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        bootstrap.probe(configured["value"])


def test_bootstrap_cannot_ignore_training_hold_or_changed_selection(
    configured: dict[str, Any],
) -> None:
    configured["database"].side_effect = ValueError("ASC_INSTALL_TRAINING_PENDING")
    with pytest.raises(ValueError, match="TRAINING_PENDING"):
        bootstrap.probe(configured["value"])
    configured["transport"].assert_not_called()
    configured["database"].side_effect = None
    configured["selected"].side_effect = [None, (b"changed", "sha256:" + "e" * 64)]
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        bootstrap.probe(configured["value"])
