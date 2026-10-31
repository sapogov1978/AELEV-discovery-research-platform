"""Two independent stores with real HTTP and the selected native commit code."""

from __future__ import annotations

import copy
import hashlib
import os
import platform
import signal
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import asc_host_artifacts as artifacts
import asc_host_install as install
import asc_host_learning as learning
import asc_host_native_bridge as native
import asc_host_runtime as runtime
from test_compute_learning import plan
from test_native_compute_state import fixture

from advance_screening.compute_learning import TrainingInbox
from advance_screening.native_compute_bridge import NativeBridgeServer
from advance_screening.training_protocol import PROFILE, checksum, encoded, read, write


@pytest.fixture
def pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    docker = tmp_path / "docker-state"
    docker.mkdir(mode=0o700)
    state, packet, run = fixture(docker)
    state.profile = PROFILE
    for name in ("requests", "results"):
        directory = docker / "learning" / name
        directory.mkdir(parents=True)
        write(directory / "owner.json", {"owner": "advance-screening"})
    inbox = TrainingInbox(docker, PROFILE)
    server = NativeBridgeServer(("127.0.0.1", 0), state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = artifacts.owner_root(tmp_path / "native-cache")
    key = host / "api.key"
    key.write_text("z" * 64)
    key.chmod(0o600)
    config = {
        "owner": "advance-screening",
        "host": {"system": "Darwin"},
        "selection": {"backend": "metal", "devices": []},
        "model_digest": "a" * 64,
        "binary_digest": "b" * 64,
        "api_key": str(key),
        "port": 18189,
        "native_compute": True,
        "client_group": os.getgid(),
    }
    learning.prepare(config, host)
    artifacts.save(
        host / "native-compute.json",
        {
            **state.expected,
            "bridge_port": server.server_port,
            "token": (state.directory / "bridge.key").read_text(),
            "training_profile": PROFILE,
        },
    )
    artifacts.save(host / "status.json", packet["status"])
    artifacts.save(host / "config.json", config)
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    client = native.Client(host, config, run)
    try:
        yield dict(
            client=client, host=host, state=state, inbox=inbox, run=run, config=config
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def submit(pair: dict[str, Any], *, confirmed: bool = True) -> dict[str, Any]:
    request = plan(confirmed=confirmed)
    request["profile"] = copy.deepcopy(PROFILE)
    request["baseline_release"]["model_sha256"] = "a" * 64
    request["baseline_release"]["engine_sha256"] = "b" * 64
    pair["inbox"].submit(request["job_id"], request)
    pair["client"].sync()
    return request


def checkpoint(
    pair: dict[str, Any],
    request: dict[str, Any],
    phase: str,
    revision: int,
    **fields: Any,
) -> dict[str, Any]:
    job = request["job_id"]
    value = {
        "owner": "advance-screening",
        "job_id": job,
        "plan_digest": checksum(encoded(request)),
        "state": phase,
        "bridge_revision": revision,
        "baseline_config": pair["config"],
        **fields,
    }
    write(pair["host"] / "learning/journal" / (job + ".json"), value)
    native.capture(pair["host"], value)
    pair["client"].sync()
    return value


def prepared(
    pair: dict[str, Any], *, confirmed: bool = True
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    request = submit(pair, confirmed=confirmed)
    checkpoint(pair, request, "STARTED", 0)
    artifact = pair["host"].parent / "training-runtime/exports/fixture/adapter.gguf"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"GGUFsoftware-fixture-only")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    candidate = {**pair["config"], "adapter": str(artifact), "adapter_digest": digest}
    checkpoint(
        pair, request, "EXPORTED", 1, adapter_sha256=digest, candidate_config=candidate
    )
    value = checkpoint(
        pair,
        request,
        "PREPARED",
        2,
        adapter_sha256=digest,
        candidate_config=candidate,
        candidate_answers=[],
        baseline_answers=[],
        engine_inference_verified=True,
        holdout_evaluated=True,
    )
    return request, value, artifact


def test_status_binding_and_transitions_live_in_docker(pair: dict[str, Any]) -> None:
    client = pair["client"]
    client.sync()
    assert client.healthy()
    state = pair["state"]
    assert state.status()["run_id"] == pair["run"]
    assert pair["host"] != state.root
    packet = read(pair["host"] / "status.json")
    packet.update(
        state="BLOCKED_MEMORY",
        reason="HOST_MEMORY_BUDGET_UNAVAILABLE",
        updated_at=datetime.now(UTC).isoformat(),
    )
    write(pair["host"] / "status.json", packet)
    client.sync()
    assert state.status()["state"] == "BLOCKED_MEMORY"
    assert len(list((state.directory / "status-history").iterdir())) == 2


def test_short_host_uptime_is_not_a_successful_bridge_ack(
    pair: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native.time, "monotonic", lambda: 1.0)
    assert pair["client"].healthy() is False


def test_real_native_commit_and_late_rollback_use_independent_stores(
    pair: dict[str, Any],
) -> None:
    request, _, artifact = prepared(pair)
    job = request["job_id"]
    digest = checksum(encoded(request))
    assert pair["inbox"].result(job)["state"] == "PREPARED"
    command = {
        "owner": "advance-screening",
        "job_id": job,
        "plan_digest": digest,
        "action": "COMMIT",
    }
    pair["inbox"].decide(job, command)
    pair["client"].sync()
    local = pair["host"] / "learning/requests" / (job + ".json")
    learning.execute(pair["host"], local, threading.Event())
    assert read(pair["host"] / "config.json")["adapter"] == str(artifact)
    pair["client"].sync()
    assert pair["inbox"].result(job)["state"] == "COMMITTED"
    pair["inbox"].decide(job, {**command, "action": "ROLLBACK"})
    pair["client"].sync()
    learning.execute(pair["host"], local, threading.Event())
    pair["client"].sync()
    assert read(pair["host"] / "config.json") == pair["config"]
    assert pair["inbox"].result(job)["state"] == "ROLLED_BACK"
    assert (
        pair["state"].artifact(
            pair["run"], hashlib.sha256(artifact.read_bytes()).hexdigest()
        )
        == artifact.read_bytes()
    )


def test_docker_checkpoint_restores_lost_native_journal_and_artifact(
    pair: dict[str, Any],
) -> None:
    request, value, artifact = prepared(pair)
    journal = pair["host"] / "learning/journal" / (request["job_id"] + ".json")
    journal.unlink()  # Only this generated fixture cache, never production data.
    artifact.unlink()
    pair["client"].sync()
    assert read(journal) == value
    assert artifact.read_bytes() == b"GGUFsoftware-fixture-only"


def test_lost_checkpoint_ack_never_retrains_or_duplicates(
    pair: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    request = submit(pair)
    original = pair["client"].request
    failed = [False]

    def lost(method: str, path: str, raw: bytes = b"", **kwargs: Any) -> Any:
        value = original(method, path, raw, **kwargs)
        if path == "/v1/native/checkpoint" and not failed[0]:
            failed[0] = True
            raise ValueError("ASC_NATIVE_BRIDGE_UNAVAILABLE")
        return value

    monkeypatch.setattr(pair["client"], "request", lost)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        checkpoint(pair, request, "STARTED", 0)
    pair["client"].sync()
    path = pair["state"].directory / "checkpoints" / request["job_id"]
    assert len(list(path.glob("[0-9]*.json"))) == 1
    assert read(path / "head.json")["bridge_revision"] == 0


def test_unvalidated_training_cannot_commit(pair: dict[str, Any]) -> None:
    request, _, _ = prepared(pair, confirmed=False)
    with pytest.raises(ValueError, match="VALIDATION_NOT_CONFIRMED"):
        pair["inbox"].decide(
            request["job_id"],
            {
                "owner": "advance-screening",
                "job_id": request["job_id"],
                "plan_digest": checksum(encoded(request)),
                "action": "COMMIT",
            },
        )


def test_connect_compute_preserves_state_and_refuses_a_live_writer(
    pair: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = pair["host"]
    config = dict(pair["config"])
    config.pop("native_compute")
    binary = root / "releases/fixture/llama-server"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"software engine fixture")
    config.update(binary=str(binary), binary_digest=artifacts.digest(binary))
    bundle = root / "bundles/fixture-package"
    bundle.mkdir(parents=True)
    module = bundle / "asc_host_native_bridge.py"
    module.write_bytes(b"# fixture package member\n")
    artifacts.save(
        bundle / "package.json",
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "files": {module.name: artifacts.digest(module)},
        },
    )
    published = bundle.parent / artifacts.digest(bundle / "package.json")
    bundle.rename(published)
    model = root / "weights/fixture.gguf"
    model.parent.mkdir()
    model.write_bytes(b"GGUFconnect-compute-software-fixture")
    config.update(
        schema_version=1,
        bundle=str(published),
        model=str(model),
        model_digest=artifacts.digest(model),
        model_identity={
            "file": model.name,
            "bytes": model.stat().st_size,
            "sha256": artifacts.digest(model),
        },
        socket_directory=None,
        client_directory=str(root.parent / "export"),
    )
    stopped = Mock()
    monkeypatch.setattr(install.services, "require_stopped", stopped)
    artifacts.save(root / "config.json", config)
    source = root.parent / "invitation.json"
    invitation = {
        **pair["client"].invitation,
        "engine_digest": config["binary_digest"],
        "model_digest": config["model_digest"],
    }
    artifacts.save(source, invitation)
    (root / "native-compute.json").unlink()  # Own generated fixture only.
    with artifacts.instance_lock(root, "runtime.lock"), pytest.raises(
        ValueError, match="QUIESCENCE"
    ):
        install.connect_compute(root, source)
    assert read(root / "config.json") == config
    result = install.connect_compute(root, source)
    assert result["native_compute"] is True
    assert read(root / "previous-config.json") == config
    assert install.connect_compute(root, source) == result
    stopped.assert_called_once()
    changed = {**invitation, "node_id": "11111111-1111-1111-1111-111111111111"}
    artifacts.save(source, changed)
    with pytest.raises(ValueError, match="EXISTING_SCOPE_CHANGED"):
        install.connect_compute(root, source)


def test_supervisor_never_starts_model_when_native_bridge_is_unavailable(
    pair: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    root, config = pair["host"], pair["config"]
    config.update(binary="/fixture/engine", model="/fixture/model", model_identity={})
    artifacts.save(root / "config.json", config)
    monkeypatch.setattr(runtime.artifacts, "digest", lambda _: config["binary_digest"])
    monkeypatch.setattr(runtime.artifacts, "verify_model", lambda *_: None)
    handlers: dict[int, Any] = {}
    monkeypatch.setattr(
        runtime.signal,
        "signal",
        lambda number, handler: handlers.setdefault(number, handler),
    )
    fake = Mock()
    fake.healthy.return_value = False
    fake.run.side_effect = lambda stop: stop.wait()
    monkeypatch.setattr(runtime.native_bridge, "Client", lambda *_: fake)
    states: list[str] = []

    def state(
        _root: Path, _config: dict[str, Any], value: str, *args: Any, **kwargs: Any
    ) -> None:
        states.append(value)
        if value == "WAITING_NATIVE_BRIDGE":
            handlers[signal.SIGTERM](0, None)

    monkeypatch.setattr(runtime, "state", state)
    process = Mock(side_effect=AssertionError("No model may start"))
    monkeypatch.setattr(runtime.subprocess, "Popen", process)
    runtime.supervise(root)
    assert states == ["STARTING", "WAITING_NATIVE_BRIDGE", "STOPPED"]
    process.assert_not_called()
