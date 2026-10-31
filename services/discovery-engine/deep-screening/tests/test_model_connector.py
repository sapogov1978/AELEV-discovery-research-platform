"""The Deep Screening model boundary is replaceable but fail closed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from deep_screening.model_connector import (
    ComputeMode,
    ModelConnector,
    ModelConnectorError,
    platform_state,
)

DIGEST = "sha256:" + "a" * 64


def status(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "release_digest": DIGEST,
        "state": "READY",
        "blocker": None,
        "capabilities": ["INFERENCE", "LORA_ADAPTER"],
        "observed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    value.update(changes)
    return value


def test_not_configured_is_visible_as_confirmed_offline() -> None:
    value = ModelConnector(None, None, 2, 30).status()
    assert value["state"] == "NOT_CONFIGURED"
    assert value["blocker"] == "DSS_MODEL_NOT_CONFIGURED"
    assert value["compute_mode"] == "LOCAL_RELEASE"
    assert platform_state(value) == "OFFLINE"


def test_exact_fresh_capabilities_are_required() -> None:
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
        return_value=status(capabilities=["INFERENCE"]),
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


def test_remote_pilot_requires_its_capability_without_claiming_lora() -> None:
    connector = ModelConnector(
        "https://model.invalid",
        DIGEST,
        2,
        30,
        ComputeMode.REMOTE_PILOT,
    )
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(capabilities=["INFERENCE", "REMOTE_PILOT"]),
    ):
        value = connector.status()
    assert value["state"] == "READY"
    assert value["compute_mode"] == "REMOTE_PILOT"
    assert value["capabilities"] == ["INFERENCE", "REMOTE_PILOT"]

    with patch.object(ModelConnector, "_request", return_value=status()):
        assert connector.status()["blocker"] == (
            "DSS_MODEL_IDENTITY_OR_CAPABILITY_INVALID"
        )
    with patch.object(
        ModelConnector,
        "_request",
        return_value=status(capabilities=["INFERENCE", "REMOTE_PILOT", "LORA_ADAPTER"]),
    ):
        assert connector.status()["blocker"] == (
            "DSS_MODEL_IDENTITY_OR_CAPABILITY_INVALID"
        )


def test_environment_rejects_automatic_or_unknown_mode() -> None:
    with patch.dict(
        "os.environ",
        {"AELEV_DSS_COMPUTE_MODE": "AUTO", "AELEV_DSS_MODEL_ENDPOINT": ""},
        clear=False,
    ):
        try:
            ModelConnector.environment()
        except ValueError as error:
            assert str(error) == "DSS_COMPUTE_MODE_INVALID"
        else:
            raise AssertionError("invalid compute mode was accepted")


def test_environment_separates_status_and_inference_timeouts() -> None:
    with patch.dict(
        "os.environ",
        {
            "AELEV_DSS_COMPUTE_MODE": "REMOTE_PILOT",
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


def test_inference_uses_stable_owner_task_and_release_envelope() -> None:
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
        value = connector.infer("job:1", {"messages": []})

    assert value["output"] == {"suitable": True}
    assert calls[0] == ("/v1/status", None)
    assert calls[1][0] == "/v1/infer"
    assert calls[1][1] is not None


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
