"""Real isolated TLS transport with a fixture backend, not Qwen accuracy tests."""

import http.client
import http.server
import json
import secrets
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_compute_learning import inbox, plan

from advance_screening.compute_runtime import ComputeServer
from advance_screening.installation_pki import atomic, authority, leaf
from advance_screening.qwen import ModelClient, verify_host_status
from advance_screening.qwen_failures import QwenFailure
from advance_screening.remote_learning import RemoteLearningBridge
from advance_screening.training_protocol import CUDA_PROFILE, checksum, encoded, write


@pytest.fixture
def remote(tmp_path: Path) -> Iterator[tuple[ModelClient, ComputeServer, Path]]:
    issuer = tmp_path / "issuer"
    authority(issuer, "own-installation")
    credentials = tmp_path / "server"
    leaf(
        credentials,
        issuer,
        name="server",
        uri="spiffe://drp.local/advance-screening/compute/own-installation",
        server_name="127.0.0.1",
    )
    atomic(credentials / "client-ca.crt", (issuer / "ca.crt").read_bytes())
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    private_key = secrets.token_urlsafe(32)
    atomic(runtime / "api.key", private_key.encode())
    atomic(
        runtime / "status.json",
        json.dumps(
            {
                "owner": "advance-screening",
                "model_digest": "fixture-model",
                "engine_digest": "fixture-engine",
                "state": "READY",
                "updated_at": datetime.now(UTC).isoformat(),
            }
        ).encode(),
    )

    class Backend(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            assert self.headers.get("Authorization") == "Bearer " + private_key
            raw = b'{"data":[{"id":"software-fixture"}]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    backend = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
    facade = ComputeServer(
        ("127.0.0.1", 0),
        root=runtime,
        installation_id="own-installation",
        backend_port=backend.server_port,
        credentials=credentials,
    )
    threads = [
        threading.Thread(target=server.serve_forever, daemon=True)
        for server in (backend, facade)
    ]
    for thread in threads:
        thread.start()
    client_root = tmp_path / "client"
    leaf(
        client_root,
        issuer,
        name="client",
        uri="spiffe://drp.local/advance-screening/control/own-installation",
    )
    atomic(client_root / "ca.crt", (issuer / "ca.crt").read_bytes())
    atomic(
        client_root / "connection.json",
        json.dumps(
            {
                "owner": "advance-screening",
                "transport": "https-mtls",
                "installation_id": "own-installation",
                "model_digest": "fixture-model",
                "url": f"https://127.0.0.1:{facade.server_port}",
            }
        ).encode(),
    )
    try:
        yield ModelClient(client_root, "fixture-model"), facade, issuer
    finally:
        for server in (facade, backend):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=5)


def test_remote_transport_has_no_shared_key_or_status_file(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, _, _ = remote
    client.host_status("fixture-engine")
    assert client.request("/v1/models")["data"][0]["id"] == "software-fixture"
    assert not (client.root / "api.key").exists()
    assert not (client.root / "status.json").exists()


def test_unready_tls_observation_cannot_pass_default_readiness(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, server, _ = remote
    path = server.root / "status.json"
    status = json.loads(path.read_bytes())
    status.update(state="BLOCKED_MEMORY", reason="HOST_MEMORY_BUDGET_UNAVAILABLE")
    atomic(path, json.dumps(status).encode())
    observation = client.request("/v1/runtime/status")
    verify_host_status(
        client.root,
        "fixture-model",
        "fixture-engine",
        observation=observation,
        allow_unready=True,
    )
    with pytest.raises(QwenFailure, match="HOST_MEMORY_BUDGET_UNAVAILABLE"):
        client.host_status("fixture-engine")
    assert not (client.root / "status.json").exists()


def test_remote_learning_uses_real_tls_and_persists_the_same_operation(
    remote: tuple[ModelClient, ComputeServer, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, server, _ = remote
    inbox(server.root)
    server.training_profile = CUDA_PROFILE
    bridge = RemoteLearningBridge(client.root)
    request = plan()
    digest = bridge.submit(request)
    assert bridge.submit(request) == digest
    assert bridge.result(request["job_id"], digest) is None
    receipt = {
        "owner": "advance-screening",
        "job_id": request["job_id"],
        "plan_digest": digest,
        "state": "PREPARED",
    }
    write(server.root / "learning/results" / (request["job_id"] + ".json"), receipt)
    assert bridge.result(request["job_id"], digest) == receipt
    bridge.decide(request["job_id"], digest, "ROLLBACK")
    assert (
        server.root / "learning/requests" / (request["job_id"] + ".rollback.json")
    ).is_file()


def test_training_submit_recovers_after_the_ack_is_lost(
    remote: tuple[ModelClient, ComputeServer, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, server, _ = remote
    inbox(server.root)
    server.training_profile = CUDA_PROFILE
    bridge, request = RemoteLearningBridge(client.root), plan()
    original = bridge.request

    def lose_reply(
        method: str, path: str, value: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        original(method, path, value)
        raise OSError("simulated lost ACK, not a failed submission")

    monkeypatch.setattr(bridge, "request", lose_reply)
    with pytest.raises(OSError):
        bridge.submit(request)
    monkeypatch.setattr(bridge, "request", original)
    assert bridge.submit(request) == checksum(encoded(request))
    files = list((server.root / "learning/requests").glob("*.json"))
    assert len(files) == 2  # one owner marker, one immutable plan


def test_remote_learning_requires_a_real_installed_executor(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, _, _ = remote
    with pytest.raises(ValueError, match="REMOTE_EXECUTOR_NOT_CONFIGURED"):
        RemoteLearningBridge(client.root)


def test_valid_certificate_for_another_installation_is_rejected(
    remote: tuple[ModelClient, ComputeServer, Path], tmp_path: Path
) -> None:
    client, _, issuer = remote
    other = tmp_path / "other"
    leaf(
        other,
        issuer,
        name="client",
        uri="spiffe://drp.local/advance-screening/control/different-installation",
    )
    for name in ("client.crt", "client.key"):
        atomic(client.root / name, (other / name).read_bytes())
    with pytest.raises(QwenFailure, match="AUTH_REJECTED"):
        client.request("/v1/models")


def test_tls_ca_replacement_is_not_accepted_implicitly(
    remote: tuple[ModelClient, ComputeServer, Path], tmp_path: Path
) -> None:
    client, _, _ = remote
    foreign = tmp_path / "foreign"
    authority(foreign, "other-installation")
    atomic(client.root / "ca.crt", (foreign / "ca.crt").read_bytes())
    with pytest.raises(QwenFailure, match="REMOTE_TLS_REJECTED"):
        client.request("/v1/models")


def test_healthy_proxy_cannot_hide_a_stale_engine(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, facade, _ = remote
    path = facade.root / "status.json"
    state = json.loads(path.read_bytes())
    state["updated_at"] = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
    atomic(path, json.dumps(state).encode())
    with pytest.raises(QwenFailure, match="IDENTITY_OR_HEARTBEAT_INVALID"):
        client.host_status("fixture-engine")


def test_no_client_certificate_is_not_a_runtime_client(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, facade, _ = remote
    context = ssl.create_default_context(cafile=str(client.root / "ca.crt"))
    connection = http.client.HTTPSConnection(
        "127.0.0.1", facade.server_port, context=context, timeout=5
    )
    try:
        # OpenSSL may close the TLS peer before the client finishes writing;
        # that secure rejection is BrokenPipe, not a successful HTTP response.
        with pytest.raises(
            (ssl.SSLError, http.client.RemoteDisconnected, BrokenPipeError)
        ):
            connection.request("GET", "/v1/models")
            connection.getresponse()
    finally:
        connection.close()
    assert client.request("/v1/models")["data"]


def test_runtime_does_not_expose_an_arbitrary_control_endpoint(
    remote: tuple[ModelClient, ComputeServer, Path],
) -> None:
    client, _, _ = remote
    with pytest.raises(QwenFailure, match="HTTP_ERROR"):
        client.request("/admin")
