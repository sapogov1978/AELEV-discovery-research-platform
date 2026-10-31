"""Deployment readiness uses fresh pinned model metadata, never model inference."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from test_installation_bindings import fixture as source

from advance_screening import installation_activation_probe as probe
from advance_screening.events import digest
from advance_screening.installation_spire import control_descriptor, parameters
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen import ModelClient
from advance_screening.repository import HEAD, ROLES


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    plan, _, _, release = source()
    raw = json.loads(release)
    model = tmp_path / "release.json"
    model.write_bytes(release)
    (tmp_path / "connection.json").write_text(
        json.dumps(control_descriptor(parameters(plan)))
    )
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_ASC_QWEN_ROOT", str(tmp_path))
    monkeypatch.setenv("AELEV_ASC_MODEL_FILE", str(model))
    monkeypatch.setenv("AELEV_ASC_MODEL_DIGEST", digest(release))
    database: dict[str, Any] = {
        "schema_head": HEAD,
        "tables": {},
        "process_control": [
            {
                "role": role,
                "desired_state": "PAUSED" if role == "worker" else "RUNNING",
                "revision": 2,
            }
            for role in sorted(ROLES)
        ],
    }
    selected = Mock(return_value=None)

    def audited(*_a: Any, **_k: Any) -> dict[str, Any]:
        return copy.deepcopy(database)

    audit = Mock(side_effect=audited)
    monkeypatch.setattr(probe, "selected", selected)
    monkeypatch.setattr(probe, "audit", audit)
    state = {
        "owner": "advance-screening",
        "installation_id": plan.installation_id,
        "state": "READY",
        "updated_at": datetime.now(UTC).isoformat(),
        "model_digest": raw["model_sha256"],
        "engine_digest": raw["engine_sha256"],
        "adapter_digest": raw.get("adapter_sha256"),
    }
    calls: list[str] = []

    def response(
        _client: ModelClient, path: str, payload: bytes | None
    ) -> dict[str, Any]:
        assert payload is None
        calls.append(path)
        if path == "/v1/runtime/status":
            return copy.deepcopy(state)
        assert path == "/v1/models"
        return {"data": [{"id": "fixture-Qwen3-8B"}]}

    monkeypatch.setattr(ModelClient, "_request", response)
    return dict(
        value={
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "database": database,
            "stage": "quiesced",
        },
        audit=audit,
        selected=selected,
        state=state,
        calls=calls,
        model=model,
        release=release,
        root=tmp_path,
    )


def test_before_start_requires_identical_database_and_fresh_model_without_inference(
    fixture: dict[str, Any],
) -> None:
    result = probe.run(fixture["value"])
    assert fixture["audit"].call_count == 2 and fixture["selected"].call_count == 2
    assert fixture["calls"] == ["/v1/runtime/status", "/v1/models"]
    assert result["code"] == "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED"
    assert result["inference_requested"] is False and result["queue_resumed"] is False


def test_active_database_release_wins_over_unavailable_mounted_base(
    fixture: dict[str, Any],
) -> None:
    fixture["selected"].return_value = (
        fixture["release"],
        digest(fixture["release"]),
    )
    fixture["model"].unlink()
    assert probe.run(fixture["value"])["bundle_digest"] == digest(fixture["release"])


@pytest.mark.parametrize("state", ["BLOCKED_MEMORY", "STOPPED", "FAILED", "TRAINING"])
def test_control_probe_does_not_require_or_contact_a_running_model(
    fixture: dict[str, Any], state: str
) -> None:
    fixture["value"]["scope"] = "control"
    fixture["state"]["state"] = state
    result = probe.run(fixture["value"])
    assert fixture["calls"] == []
    assert fixture["audit"].call_count == 2
    assert fixture["selected"].call_count == 2
    assert result["model_connection_verified"] is False
    assert result["queue_resumed"] is False


def test_control_probe_works_when_model_network_is_completely_unavailable(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture["value"]["scope"] = "control"
    transport = Mock(side_effect=ModelUnavailable("ASC_QWEN_CONNECTION_REFUSED"))
    monkeypatch.setattr(ModelClient, "_request", transport)
    result = probe.run(fixture["value"])
    transport.assert_not_called()
    assert result["model_connection_verified"] is False


@pytest.mark.parametrize("scope", [None, True, 1, "skip", "model", ""])
def test_unknown_scope_cannot_bypass_probe_validation(
    fixture: dict[str, Any], scope: Any
) -> None:
    fixture["value"]["scope"] = scope
    with pytest.raises(ValueError, match="REQUEST_INVALID"):
        probe.run(fixture["value"])
    assert not fixture["calls"]


def test_control_probe_still_rejects_a_changed_connection(
    fixture: dict[str, Any],
) -> None:
    fixture["value"]["scope"] = "control"
    path = fixture["root"] / "connection.json"
    descriptor = json.loads(path.read_bytes())
    descriptor["url"] = "https://different.example.test"
    path.write_text(json.dumps(descriptor))
    with pytest.raises(ValueError, match="CONNECTION_CHANGED"):
        probe.run(fixture["value"])
    assert not fixture["calls"]


@pytest.mark.parametrize(
    "wrong",
    ["engine_digest", "model_digest", "adapter_digest", "installation_id", "age"],
)
def test_remote_identity_or_freshness_failure_is_not_readiness(
    fixture: dict[str, Any], wrong: str
) -> None:
    if wrong == "age":
        fixture["state"]["updated_at"] = (
            datetime.now(UTC) - timedelta(seconds=90)
        ).isoformat()
    else:
        fixture["state"][wrong] = "different"
    with pytest.raises(ModelUnavailable):
        probe.run(fixture["value"])
    assert "/v1/models" not in fixture["calls"]


@pytest.mark.parametrize("when", ["before", "after"])
def test_database_drift_cannot_return_ready(fixture: dict[str, Any], when: str) -> None:
    changed: dict[str, Any] = {
        **fixture["value"]["database"],
        "tables": {"changed": {}},
    }
    fixture["audit"].side_effect = (
        [changed] if when == "before" else [fixture["value"]["database"], changed]
    )
    with pytest.raises(ValueError, match="DATABASE_CHANGED"):
        probe.run(fixture["value"])
    if when == "before":
        assert not fixture["selected"].called and not fixture["calls"]


def test_running_probe_does_not_demand_absence_of_normal_sql_clients(
    fixture: dict[str, Any],
) -> None:
    fixture["value"]["stage"] = "running"
    probe.run(fixture["value"])
    assert not fixture["audit"].called
    assert fixture["selected"].call_count == 2


def test_selection_change_during_model_probe_is_rejected(
    fixture: dict[str, Any],
) -> None:
    fixture["selected"].side_effect = [
        None,
        (fixture["release"], digest(fixture["release"])),
    ]
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        probe.run(fixture["value"])


def test_wrong_connection_does_not_call_model(fixture: dict[str, Any]) -> None:
    path = fixture["root"] / "connection.json"
    descriptor = json.loads(path.read_bytes())
    descriptor["url"] = "https://different.example.test"
    path.write_text(json.dumps(descriptor))
    with pytest.raises(ValueError, match="CONNECTION_CHANGED"):
        probe.run(fixture["value"])
    assert not fixture["calls"]


def test_selection_queries_are_read_only_and_repository_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = {
        "process_control": [
            {"role": "worker", "desired_state": "PAUSED", "revision": 2}
        ]
    }
    repository = MagicMock()
    connection = repository.engine.connect.return_value.__enter__.return_value
    queries: list[str] = []

    def execute(statement: Any) -> Any:
        sql = str(statement)
        queries.append(sql)
        if "FROM process_control" in sql:
            return Mock(mappings=Mock(return_value=expected["process_control"]))
        if "stage_model_selection" in sql:
            return Mock(
                mappings=Mock(return_value=Mock(one_or_none=Mock(return_value=None)))
            )
        return Mock()

    connection.execute.side_effect = execute
    monkeypatch.setattr(probe, "Repository", Mock(return_value=repository))
    monkeypatch.setattr(probe, "database_url", lambda: "postgresql+psycopg://fixture")
    assert probe.selected(expected) is None
    assert queries[0] == "SET TRANSACTION READ ONLY"
    assert all(sql.startswith(("SET ", "SELECT ")) for sql in queries)
    repository.close.assert_called_once()
    repository.verify_schema.assert_called_once()


@pytest.mark.parametrize(
    "error,code",
    [
        ("ASC_SCHEMA_NOT_READY", "PROBE_SCHEMA_CHANGED"),
        ("ASC_PROCESS_STATE_INVALID", "PROBE_COMMANDS_CHANGED"),
        ("private driver detail", "PROBE_SCHEMA_NOT_READY"),
    ],
)
def test_running_selection_requires_canonical_schema_verification(
    monkeypatch: pytest.MonkeyPatch,
    error: str,
    code: str,
) -> None:
    repository = Mock()
    repository.verify_schema.side_effect = RuntimeError(error)
    monkeypatch.setattr(probe, "Repository", Mock(return_value=repository))
    monkeypatch.setattr(probe, "database_url", lambda: "postgresql+psycopg://fixture")
    with pytest.raises(ValueError, match=code):
        probe.selected({"process_control": []})
    assert not repository.engine.connect.called
    repository.close.assert_called_once()


@pytest.mark.parametrize(
    "paused,training", [(False, False), (True, False), (True, True)]
)
def test_initial_readiness_requires_paused_worker_before_any_model_call(
    fixture: dict[str, Any],
    paused: bool,
    training: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = MagicMock()
    connection = repository.engine.connect.return_value.__enter__.return_value
    control = copy.deepcopy(fixture["value"]["database"]["process_control"])
    if not paused:
        next(row for row in control if row["role"] == "worker")[
            "desired_state"
        ] = "RUNNING"
    connection.execute.return_value.mappings.return_value = control
    connection.execute.return_value.scalar_one.return_value = training
    monkeypatch.setattr(probe, "Repository", Mock(return_value=repository))
    monkeypatch.setattr(probe, "database_url", lambda: "postgresql+psycopg://fixture")
    value = {k: v for k, v in fixture["value"].items() if k != "database"}
    value["stage"] = "initial"
    if training:
        with pytest.raises(ValueError, match="PROBE_TRAINING_ACTIVE"):
            probe.initial(value)
        assert not fixture["calls"]
    elif paused:
        assert probe.initial(value)["code"] == "ASC_INSTALL_RUNTIME_PREFLIGHT_VERIFIED"
        assert fixture["calls"] == ["/v1/runtime/status", "/v1/models"]
    else:
        with pytest.raises(ValueError, match="PROBE_DATABASE_INVALID"):
            probe.initial(value)
        assert not fixture["calls"]
    repository.verify_schema.assert_called_once()
    repository.close.assert_called_once()
    assert not fixture["audit"].called
