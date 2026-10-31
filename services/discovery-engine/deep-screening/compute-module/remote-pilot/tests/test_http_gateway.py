from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from urllib.request import Request, build_opener

import pytest

from deep_screening_remote_pilot.configuration import ProviderEndpoints, Settings
from deep_screening_remote_pilot.gateway import GatewayServer, GatewayState

DIGEST = "sha256:" + "a" * 64


class Provider:
    def probe(self) -> None:
        return None

    def infer(self, payload: bytes) -> dict[str, object]:
        request = json.loads(payload)
        assert request["model"] == "qwen3.8-max-0902"
        return {
            "decision": "REVIEW",
            "candidates": [],
            "unknown_scope": "The bounded fixture contains no candidate.",
        }


def test_owner_http_contract_works_against_fake_provider(tmp_path: Path) -> None:
    settings = Settings(
        release_digest=DIGEST,
        bind_address="127.0.0.1",
        port=0,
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
    gateway = GatewayState(settings, Provider())
    gateway.force_probe()
    try:
        server = GatewayServer(("127.0.0.1", 0), gateway)
    except PermissionError:
        pytest.skip("sandbox forbids loopback listeners")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        status = json.loads(
            build_opener().open(f"http://127.0.0.1:{port}/v1/status").read()
        )
        assert status["state"] == "READY"
        instruction = "Find evidenced sensor surfaces."
        owner_request: dict[str, object] = {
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
                        "text": "Public fixture",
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
        response = build_opener().open(
            Request(
                f"http://127.0.0.1:{port}/v1/infer",
                method="POST",
                data=json.dumps(owner_request).encode(),
                headers={"Content-Type": "application/json"},
            )
        )
        result = json.loads(response.read())
        assert result["request_id"] == "job:attempt-1"
        assert result["output"]["decision"] == "REVIEW"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
