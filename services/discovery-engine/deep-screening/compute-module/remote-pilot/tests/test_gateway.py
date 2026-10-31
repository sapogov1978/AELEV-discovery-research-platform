from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from deep_screening_remote_pilot.configuration import ProviderEndpoints, Settings
from deep_screening_remote_pilot.gateway import GatewayState, peer_allowed
from deep_screening_remote_pilot.provider import ProviderError

DIGEST = "sha256:" + "a" * 64


class Provider:
    def __init__(self) -> None:
        self.probe_error: ProviderError | None = None
        self.infer_error: ProviderError | None = None
        self.probes = 0
        self.calls = 0

    def probe(self) -> None:
        self.probes += 1
        if self.probe_error:
            raise self.probe_error

    def infer(self, payload: bytes) -> dict[str, object]:
        del payload
        self.calls += 1
        if self.infer_error:
            raise self.infer_error
        return {
            "decision": "REVIEW",
            "candidates": [],
            "unknown_scope": "Insufficient evidence.",
        }


def settings(tmp_path: Path) -> Settings:
    return Settings(
        release_digest=DIGEST,
        bind_address="127.0.0.1",
        port=18486,
        tls_root=tmp_path,
        insecure_local=True,
        allowed_client_spiffe_id=None,
        api_key_file=tmp_path / "api-key",
        endpoints=ProviderEndpoints(
            "https://example/responses", "https://example/models"
        ),
        provider_timeout_seconds=120,
        probe_timeout_seconds=5,
        probe_interval_seconds=60,
        max_output_tokens=32768,
    )


def request() -> dict[str, object]:
    instruction = "Find evidenced sensor surfaces."
    return {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "request_id": "job:attempt-1",
        "release_digest": DIGEST,
        "input": {
            "schema_version": 1,
            "target_url": "https://example.com/",
            "instruction": instruction,
            "instruction_digest": "sha256:"
            + hashlib.sha256(instruction.encode()).hexdigest(),
            "documents": [
                {
                    "url": "https://example.com/",
                    "status": 200,
                    "content_digest": "sha256:" + "b" * 64,
                    "text": "Public material",
                    "links": [],
                }
            ],
            "limits": {
                "maximum_pages": 8,
                "maximum_depth": 1,
                "maximum_bytes_per_page": 131072,
                "exact_target_only": True,
            },
        },
    }


def test_ready_gateway_returns_owner_envelope(tmp_path: Path) -> None:
    provider = Provider()
    gateway = GatewayState(settings(tmp_path), provider)
    gateway.force_probe()
    value = gateway.infer(request())
    assert value["request_id"] == "job:attempt-1"
    assert value["release_digest"] == DIGEST
    assert value["output"]["decision"] == "REVIEW"  # type: ignore[index]
    assert provider.calls == 1


def test_ambiguous_provider_result_becomes_review_without_retry(tmp_path: Path) -> None:
    provider = Provider()
    provider.infer_error = ProviderError(
        "DSS_REMOTE_PROVIDER_RESULT_UNKNOWN", ambiguous=True
    )
    gateway = GatewayState(settings(tmp_path), provider)
    gateway.force_probe()
    value = gateway.infer(request())
    assert value["output"]["decision"] == "REVIEW"  # type: ignore[index]
    assert "automatic retry is forbidden" in value["output"]["unknown_scope"]  # type: ignore[index]
    assert gateway.status()["state"] == "BLOCKED"
    assert provider.calls == 1


def test_authorization_failure_blocks_gateway(tmp_path: Path) -> None:
    provider = Provider()
    provider.infer_error = ProviderError("DSS_REMOTE_PROVIDER_AUTHORIZATION_FAILED")
    gateway = GatewayState(settings(tmp_path), provider)
    gateway.force_probe()
    with pytest.raises(ProviderError, match="AUTHORIZATION_FAILED"):
        gateway.infer(request())
    assert gateway.status()["state"] == "BLOCKED"


def test_peer_identity_requires_one_exact_uri_san() -> None:
    expected = "spiffe://local.aelev/deep-screening/runtime/test-installation"
    assert peer_allowed({"subjectAltName": (("URI", expected),)}, expected)
    assert not peer_allowed(
        {"subjectAltName": (("URI", expected), ("URI", expected + "-other"))},
        expected,
    )
    assert not peer_allowed(
        {"subjectAltName": (("URI", expected + "-other"),)}, expected
    )
