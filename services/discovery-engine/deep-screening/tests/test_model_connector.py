"""The Deep Screening model boundary is replaceable but fail closed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from admission_fixtures import configure

from deep_screening.model_connector import (
    ModelConnector,
    ModelConnectorError,
    platform_state,
)
from deep_screening.research import INSTRUCTION_DIGEST

DIGEST = "sha256:" + "a" * 64


def status(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "release_digest": DIGEST,
        "state": "READY",
        "blocker": None,
        "capabilities": ["INFERENCE"],
        "observed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    value.update(changes)
    return value


def test_not_configured_is_visible_as_confirmed_offline() -> None:
    value = ModelConnector(None, None, 2, 30).status()
    assert value["state"] == "NOT_CONFIGURED"
    assert value["blocker"] == "DSS_MODEL_NOT_CONFIGURED"
    assert value["compute_mode"] == "OPAQUE_PROVIDER"
    assert platform_state(value) == "OFFLINE"


def test_missing_https_credentials_are_a_status_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_MODEL_ENDPOINT", "https://provider.invalid")
    monkeypatch.setenv("AELEV_DSS_MODEL_RELEASE_DIGEST", DIGEST)
    monkeypatch.delenv("AELEV_DSS_MODEL_CLIENT_SECRET_ROOT", raising=False)
    value = ModelConnector.environment().status()
    assert value["state"] == "UNREACHABLE"
    assert value["blocker"] == "DSS_MODEL_CREDENTIALS_UNAVAILABLE"


def test_exact_fresh_capabilities_are_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    with patch.object(ModelConnector, "_request", return_value=status()):
        assert connector.status()["state"] == "READY"
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(owner="advance-screening"),
    ):
        assert connector.status()["blocker"] == (
            "DSS_MODEL_IDENTITY_OR_CAPABILITY_INVALID"
        )
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(capabilities=["INFERENCE", "LORA_ADAPTER"]),
    ):
        assert connector.status()["blocker"] == (
            "DSS_MODEL_IDENTITY_OR_CAPABILITY_INVALID"
        )
    stale = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(observed_at=stale),
    ):
        assert connector.status()["blocker"] == "DSS_MODEL_STATUS_STALE"


def test_environment_does_not_select_a_provider_or_model() -> None:
    with patch.dict(
        "os.environ",
        {
            "AELEV_DSS_COMPUTE_MODE": "REMOTE_PILOT",
            "AELEV_DSS_REMOTE_PROVIDER_MODEL_ID": "provider-owned",
            "AELEV_DSS_MODEL_ENDPOINT": "",
        },
        clear=False,
    ):
        connector = ModelConnector.environment()
    assert connector.endpoint is None
    assert connector.required_capabilities == frozenset({"INFERENCE"})


def test_environment_separates_status_and_inference_timeouts() -> None:
    with patch.dict(
        "os.environ",
        {
            "AELEV_DSS_MODEL_ENDPOINT": "http://127.0.0.1:18486",
            "AELEV_DSS_MODEL_RELEASE_DIGEST": DIGEST,
            "AELEV_DSS_MODEL_TIMEOUT_SECONDS": "3",
            "AELEV_DSS_MODEL_INFERENCE_TIMEOUT_SECONDS": "150",
            "AELEV_DSS_ENVIRONMENT": "local",
        },
        clear=False,
    ):
        connector = ModelConnector.environment()
    assert connector.timeout_seconds == 3
    assert connector.inference_timeout_seconds == 150


def test_inference_uses_stable_owner_task_and_release_envelope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    calls: list[tuple[str, bytes | None]] = []

    def request(path: str, body: bytes | None = None) -> dict[str, object]:
        calls.append((path, body))
        if path == "/v1/status":
            return status()
        return {
            "schema_version": 1,
            "owner": "deep-screening",
            "task": "SENSOR_SURFACE",
            "request_id": "job:1",
            "release_digest": DIGEST,
            "output": {"suitable": True},
        }

    with patch.object(ModelConnector, "_request", side_effect=request):
        value = connector.infer(
            "job:1", {"instruction_digest": INSTRUCTION_DIGEST, "text": "界"}
        )

    assert value["output"] == {"suitable": True}
    assert calls[0] == ("/v1/status", None)
    assert calls[1][0] == "/v1/infer"
    assert calls[1][1] is not None
    assert "界".encode() in calls[1][1]


def test_oversized_request_is_rejected_before_inference_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(tmp_path, monkeypatch)
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    with patch.object(ModelConnector, "_request", return_value=status()) as request:
        with pytest.raises(ModelConnectorError, match="REQUEST_TOO_LARGE"):
            connector.infer(
                "job:1",
                {"instruction_digest": INSTRUCTION_DIGEST, "text": "界" * 360_000},
            )
        assert [call.args[0] for call in request.call_args_list] == ["/v1/status"]


def test_unreachable_state_is_unknown_not_claimed_stopped() -> None:
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    with patch.object(
        ModelConnector,
        "_request",
        side_effect=ModelConnectorError("DSS_MODEL_UNREACHABLE"),
    ):
        value = connector.status()
    assert value["state"] == "UNREACHABLE"
    assert platform_state(value) == "UNKNOWN"


def test_transport_ready_without_owner_decision_cannot_claim_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from deep_screening.worker import run_once

    monkeypatch.delenv("AELEV_DSS_COMPUTE_ADMISSION_FILE", raising=False)
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    repository = Mock()
    repository.desired_state.return_value = ("RUNNING", 0)
    repository.claim.side_effect = AssertionError("must not claim without admission")
    with patch.object(ModelConnector, "_request", return_value=status()):
        observed = connector.status()
        assert observed["provider_state"] == "READY"
        assert observed["state"] == "BLOCKED"
        assert observed["blocker"] == "DSS_COMPUTE_ADMISSION_MISSING"
        assert not run_once(repository, connector, Mock(), "worker-test")
    repository.claim.assert_not_called()


def test_wrong_instruction_blocks_status_and_infer_before_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch, scopes=("sha256:" + "e" * 64,))
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    with patch.object(ModelConnector, "_request", return_value=status()) as request:
        assert connector.status()["blocker"] == "DSS_COMPUTE_ADMISSION_SCOPE_MISMATCH"
        with pytest.raises(ModelConnectorError, match="SCOPE_MISMATCH"):
            connector.infer("job:1", {"instruction_digest": INSTRUCTION_DIGEST})
        assert all(call.args[0] == "/v1/status" for call in request.call_args_list)


def test_status_rejects_timezone_missing_without_raising_to_api() -> None:
    connector = ModelConnector("https://model.invalid", DIGEST, 2, 30)
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(observed_at="2026-11-11T01:00:00"),
    ):
        assert connector.status()["blocker"] == "DSS_MODEL_STATUS_INVALID"
