from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from deep_screening_remote_pilot.configuration import Settings, provider_endpoints

DIGEST = "sha256:" + "a" * 64


def environment(tmp_path: Path) -> dict[str, str]:
    key = tmp_path / "api-key"
    key.write_text("secret")
    return {
        "AELEV_DSS_COMPUTE_MODE": "REMOTE_PILOT",
        "AELEV_DSS_MODEL_MODULE_RELEASE_DIGEST": DIGEST,
        "AELEV_DSS_MODEL_MODULE_BIND_ADDRESS": "127.0.0.1",
        "AELEV_DSS_MODEL_MODULE_PORT": "18486",
        "AELEV_DSS_MODEL_MODULE_TLS_ROOT": str(tmp_path / "tls"),
        "AELEV_DSS_MODEL_MODULE_INSECURE_LOCAL": "true",
        "AELEV_DSS_REMOTE_PROVIDER": "ALIBABA_MODEL_STUDIO",
        "AELEV_DSS_REMOTE_PROVIDER_BASE_URL": (
            "https://workspace-1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
        ),
        "AELEV_DSS_REMOTE_PROVIDER_MODEL_ID": "qwen3.8-max-0902",
        "AELEV_DSS_REMOTE_PROVIDER_REASONING_EFFORT": "xhigh",
        "AELEV_DSS_REMOTE_PROVIDER_API_KEY_FILE": str(key),
        "AELEV_DSS_REMOTE_PROVIDER_MAX_CONCURRENCY": "1",
    }


def test_settings_accept_only_the_closed_remote_profile(tmp_path: Path) -> None:
    with patch.dict(os.environ, environment(tmp_path), clear=True):
        settings = Settings.environment()
    assert settings.endpoints.responses.endswith("/compatible-mode/v1/responses")
    assert settings.endpoints.models.endswith("/api/v1/models")
    assert settings.max_output_tokens == 32768


@pytest.mark.parametrize(
    "url",
    [
        "http://workspace-1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
        "https://provider.example/compatible-mode/v1",
        "https://workspace-1.ap-southeast-1.maas.aliyuncs.com/other",
        "https://user:pass@workspace-1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    ],
)
def test_provider_endpoint_cannot_be_redirected(url: str) -> None:
    with pytest.raises(ValueError, match="BASE_URL_INVALID"):
        provider_endpoints(url)


def test_insecure_server_is_loopback_only(tmp_path: Path) -> None:
    values = environment(tmp_path)
    values["AELEV_DSS_MODEL_MODULE_BIND_ADDRESS"] = "0.0.0.0"
    with (
        patch.dict(os.environ, values, clear=True),
        pytest.raises(ValueError, match="INSECURE_NON_LOOPBACK"),
    ):
        Settings.environment()


def test_production_server_requires_exact_client_spiffe_id(tmp_path: Path) -> None:
    values = environment(tmp_path)
    values["AELEV_DSS_MODEL_MODULE_BIND_ADDRESS"] = "0.0.0.0"
    values["AELEV_DSS_MODEL_MODULE_INSECURE_LOCAL"] = "false"
    with (
        patch.dict(os.environ, values, clear=True),
        pytest.raises(ValueError, match="CLIENT_SPIFFE_ID_INVALID"),
    ):
        Settings.environment()
    values["AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID"] = (
        "spiffe://local.aelev/deep-screening/runtime/test-installation"
    )
    with patch.dict(os.environ, values, clear=True):
        settings = Settings.environment()
    assert (
        settings.allowed_client_spiffe_id
        == values["AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID"]
    )
