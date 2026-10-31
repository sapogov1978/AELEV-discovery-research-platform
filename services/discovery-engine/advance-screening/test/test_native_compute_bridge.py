"""Real local bridge sockets, bounded requests and the existing mTLS facade."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from test_compute_mtls import remote as base_remote  # noqa: F401
from test_native_compute_state import fixture

from advance_screening.compute_bootstrap import SERVICE
from advance_screening.installation_client import reserve_root
from advance_screening.installation_native import configure
from advance_screening.native_compute_bridge import NativeBridgeServer
from advance_screening.native_compute_state import NativeComputeState
from advance_screening.qwen import ModelClient
from advance_screening.qwen_failures import QwenFailure
from advance_screening.training_protocol import encoded

__all__ = ["base_remote"]


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[tuple[NativeBridgeServer, dict[str, Any], str]]:
    state, packet, run = fixture(tmp_path)
    server = NativeBridgeServer(("127.0.0.1", 0), state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, packet, run
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(
    server: NativeBridgeServer,
    method: str,
    path: str,
    raw: bytes = b"",
    *,
    run: str | None = None,
    token: bool = True,
) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    headers = {"Content-Length": str(len(raw))}
    if token:
        headers["Authorization"] = (
            "Bearer " + (server.native.directory / "bridge.key").read_text()
        )
    if run is not None:
        headers["X-Aelev-Native-Run"] = run
    try:
        connection.request(method, path, raw, headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_authenticated_status_artifact_and_repeat(
    bridge: tuple[NativeBridgeServer, dict[str, Any], str],
) -> None:
    server, packet, run = bridge
    path = "/v1/native/status"
    assert (
        request(server, "POST", path, encoded(packet), run=run, token=False)[0] == 403
    )
    first = request(server, "POST", path, encoded(packet), run=run)
    assert first[0] == 200
    assert request(server, "POST", path, encoded(packet), run=run) == first
    raw = b"GGUFfixture-data"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = "/v1/native/artifacts/" + digest
    assert request(server, "PUT", artifact, raw, run=run)[0] == 200
    assert request(server, "GET", artifact, run=run) == (200, raw)
    assert request(server, "GET", "/v1/native/pending", run=run) == (
        200,
        b'{"owner":"advance-screening","pending":null}',
    )


@pytest.mark.parametrize(
    "path",
    [
        "/v1/native/status?x=1",
        "/v1/native/../../config.json",
        "/v1/chat/completions",
        "/shell",
    ],
)
def test_bridge_has_no_generic_read_proxy_or_command(
    bridge: tuple[NativeBridgeServer, dict[str, Any], str], path: str
) -> None:
    server, _, run = bridge
    assert request(server, "POST", path, b"{}", run=run)[0] == 404


def test_framing_and_bounded_body(
    bridge: tuple[NativeBridgeServer, dict[str, Any], str],
) -> None:
    server, _, _ = bridge
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    token = (server.native.directory / "bridge.key").read_text()
    try:
        connection.putrequest("POST", "/v1/native/status")
        connection.putheader("Authorization", "Bearer " + token)
        connection.putheader("Content-Length", "0")
        connection.putheader("Content-Length", "1")
        connection.endheaders()
        assert connection.getresponse().status == 400
    finally:
        connection.close()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(
            "POST",
            "/v1/native/status",
            b"",
            {"Authorization": "Bearer " + token, "Content-Length": "65537"},
        )
        assert connection.getresponse().status == 413
    finally:
        connection.close()


def test_fenced_host_cannot_mutate_artifact_after_new_run(tmp_path: Path) -> None:
    state, packet, run = fixture(tmp_path)
    state.publish_status(packet, run)
    original = state.active
    checked_under_lock: list[bool] = []

    def active(identifier: str) -> dict[str, Any]:
        import fcntl

        with (state.directory / "state.lock").open("a+b") as probe, pytest.raises(
            BlockingIOError
        ):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checked_under_lock.append(True)
        return original(identifier)

    state.active = active  # type: ignore[method-assign]
    raw = b"GGUFfixture"
    digest = hashlib.sha256(raw).hexdigest()
    state.put_artifact(run, digest, raw)
    assert state.artifact(run, digest) == raw
    assert checked_under_lock == [True, True]


@pytest.fixture
def remote(request: pytest.FixtureRequest) -> Any:
    return request.getfixturevalue("base_remote")


def test_mtls_facade_reads_docker_native_state_and_private_backend(
    remote: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, facade, _ = remote
    state = NativeComputeState(
        facade.root,
        installation_id=facade.installation_id,
        node_id=str(uuid4()),
        model_digest="a" * 64,
        engine_digest="b" * 64,
        backend_port=facade.backend_port,
    )
    binding = {
        k: state.expected[k]
        for k in (
            "owner",
            "node_id",
            "model_digest",
            "engine_digest",
            "backend_port",
            "backend",
            "host_system",
        )
    }
    state.bind({**binding, "api_key": (facade.root / "api.key").read_text()})
    run = str(uuid4())
    packet: dict[str, Any] = {
        "owner": "advance-screening",
        "node_id": state.expected["node_id"],
        "sequence": 1,
        "status": {
            "owner": "advance-screening",
            "state": "READY",
            "backend": "metal",
            "model_digest": "a" * 64,
            "engine_digest": "b" * 64,
            "updated_at": datetime.now(UTC).isoformat(),
            "run_id": run,
            "admission": "NOT_GRANTED",
        },
    }
    state.publish_status(packet, run)
    facade.native = state
    client_root = facade.root.parent / "client"
    descriptor = json.loads((client_root / "connection.json").read_bytes())
    descriptor["model_digest"] = "a" * 64
    (client_root / "connection.json").write_bytes(encoded(descriptor))
    client = ModelClient(client_root, "a" * 64)
    lookup = socket.getaddrinfo

    def resolve(host: str, *args: Any, **kwargs: Any) -> Any:
        return lookup(
            "127.0.0.1" if host == "host.docker.internal" else host, *args, **kwargs
        )

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    (facade.root / "status.json").unlink()  # No fallback to a host-mounted status.
    (facade.root / "api.key").unlink()  # Backend key comes only from owned binding.
    client.host_status("b" * 64)
    assert client.request("/v1/runtime/status")["state"] == "READY"
    assert client.request("/v1/models")["data"][0]["id"] == "software-fixture"
    packet["status"]["updated_at"] = (
        datetime.now(UTC) - timedelta(minutes=2)
    ).isoformat()
    (state.directory / "status-head.json").write_bytes(encoded(packet))
    with pytest.raises(QwenFailure, match="RUNTIME_NOT_READY"):
        client.host_status("b" * 64)


def test_native_installation_is_idempotent_and_keeps_secrets_in_volume(
    tmp_path: Path,
) -> None:
    root = reserve_root(tmp_path / "compute", "compute", "own-installation")
    (root / "installation.json").write_bytes(
        encoded({"owner": "advance-screening", "installation_id": "own-installation"})
    )
    model = json.loads((SERVICE / "model-lock.json").read_bytes())["models"][0][
        "sha256"
    ]
    plan = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": "own-installation",
        "node_id": str(uuid4()),
        "model_digest": model,
        "engine_digest": "b" * 64,
        "backend_port": 18189,
        "backend": "metal",
        "host_system": "Darwin",
        "training_profile": None,
    }
    source = tmp_path / "plan.json"
    source.write_bytes(encoded(plan))
    configure(source, root)
    before = (root / "native-invitation.json").read_bytes()
    configure(source, root)
    assert (root / "native-invitation.json").read_bytes() == before
    assert not (root / "runtime/api.key").exists()
    assert not (root / "weights").exists()  # No Linux Metal model download.
    plan["engine_digest"] = "c" * 64
    source.write_bytes(encoded(plan))
    with pytest.raises(ValueError, match="COLLISION"):
        configure(source, root)


def test_invalid_native_plan_is_rejected_before_persistence(tmp_path: Path) -> None:
    root = reserve_root(tmp_path / "compute", "compute", "own-installation")
    (root / "installation.json").write_bytes(
        encoded({"owner": "advance-screening", "installation_id": "own-installation"})
    )
    source = tmp_path / "plan.json"
    source.write_bytes(
        encoded({"owner": "advance-screening", "installation_id": "own-installation"})
    )
    with pytest.raises(ValueError, match="PLAN_INVALID"):
        configure(source, root)
    assert not (root / "native-plan.json").exists()


def test_real_metal_compose_merge_keeps_native_port_private(tmp_path: Path) -> None:
    if shutil.which("docker") is None:
        pytest.skip("The canonical Compose CLI is required for this syntax check")
    environment = {
        k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "TMPDIR"}
    }
    environment.update(
        AELEV_ASC_COMPUTE_PROJECT="asc-native-compose-proof",
        AELEV_ASC_INSTALLER_IMAGE="aelev/asc-installer:fixture",
        AELEV_ASC_COMPUTE_IMAGE="aelev/asc-native:fixture",
        AELEV_ASC_COMPUTE_BIND_ADDRESS="127.0.0.1",
        AELEV_ASC_COMPUTE_PUBLIC_PORT="18190",
        AELEV_ASC_COMPUTE_STATE_VOLUME="asc-native-compose-proof-state",
        AELEV_ASC_NATIVE_PLAN=str(tmp_path / "plan.json"),
    )
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-f",
            "deployment/compose.compute.yml",
            "-f",
            "deployment/compose.compute.metal.yml",
            "config",
            "--format",
            "json",
        ],
        cwd=SERVICE,
        env=environment,
        capture_output=True,
        check=True,
        timeout=30,
    )
    services = json.loads(result.stdout)["services"]
    runtime = services["advance-screening-compute-runtime"]
    native = next(p for p in runtime["ports"] if int(p["target"]) == 18192)
    assert native["host_ip"] == "127.0.0.1"
    assert runtime["command"] == ["serve-native"]
    assert int(runtime["mem_limit"]) == 512 * 1024**2
    prepare = services["advance-screening-compute-prepare"]
    assert prepare["command"] == ["prepare-native"]
    assert "advance-screening-compute-native-plan" in prepare["depends_on"]
