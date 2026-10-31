"""Real isolated launchd/child/HTTP/lease transfer with software model fixtures."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE / "host-runtime"))
sys.path.insert(0, str(SERVICE / "src"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_installation_state as configuration  # noqa: E402
import asc_host_model_observation as observation  # noqa: E402
import asc_host_model_transfer as transfer  # noqa: E402
import asc_host_runtime as runtime  # noqa: E402
import asc_host_services as services  # noqa: E402


def bundle(root: Path, name: str) -> Path:
    stage = root / "bundles" / name
    stage.mkdir(parents=True, mode=0o700)
    shutil.copyfile(
        SERVICE / "test/native-model-fixture/asc_host_runtime.py",
        stage / "asc_host_runtime.py",
    )
    shutil.copyfile(
        SERVICE / "host-runtime/asc_host_artifacts.py", stage / "asc_host_artifacts.py"
    )
    (stage / "asc_host_native_bridge.py").write_bytes(
        b"# Not a model: package validation fixture.\n"
    )
    (stage / "fixture-generation.txt").write_text(name)
    manifest = {
        "owner": "advance-screening",
        "schema_version": 1,
        "files": {p.name: artifacts.digest(p) for p in sorted(stage.iterdir())},
    }
    artifacts.save(stage / "package.json", manifest)
    result = stage.parent / artifacts.digest(stage / "package.json")
    stage.rename(result)
    installer.verify_bundle(result)
    return result


def wait_ready(root: Path, config: dict[str, Any]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (root / "status.json").exists():
            state = json.loads((root / "status.json").read_bytes())
            if state.get("state") == "READY" and runtime.ready(config):
                return
        time.sleep(0.2)
    raise ValueError("NATIVE_FIXTURE_NOT_READY")


def run(directory: Path, lose_ack: bool) -> dict[str, Any]:
    assert sys.platform == "darwin" and sys.version_info[:2] == (3, 13)
    directory = directory.resolve(strict=True)
    assert not any(directory.iterdir()) and directory.stat().st_mode & 0o777 == 0o700
    label = "com.aelev.advance-screening.model-transfer-proof." + uuid4().hex
    old_label, old_path = services.LABEL, services.service_path
    working = old_path("Darwin")
    assert working is not None
    working_sha = artifacts.digest(working)
    services.LABEL = label
    root = artifacts.owner_root(directory / "native")
    path = directory / (label + ".plist")
    services.service_path = lambda _system: path
    actor = transfer.Launchd()
    assert actor.target.endswith("/" + label) and old_label not in label
    assert actor.absent()
    installation = str(uuid4())
    artifacts.api_key(root)
    executable = root / "releases/fixture/llama-server"
    executable.parent.mkdir(parents=True, mode=0o700)
    subprocess.run(
        [
            "/usr/bin/clang",
            "-Os",
            str(SERVICE / "test/native-model-fixture/engine.c"),
            "-o",
            str(executable),
        ],
        check=True,
        timeout=30,
    )
    model = root / "weights/fixture.gguf"
    model.parent.mkdir(mode=0o700)
    model.write_bytes(b"GGUFsoftware-model-lifecycle-fixture")
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    config: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "host": {"system": "Darwin", "architecture": "arm64", "gpus": []},
        "selection": {"backend": "metal", "devices": []},
        "python": sys.executable,
        "binary": str(executable),
        "binary_digest": artifacts.digest(executable),
        "bundle": str(bundle(root, "old")),
        "model": str(model),
        "model_digest": artifacts.digest(model),
        "api_key": str(root / "api.key"),
        "model_identity": {
            "file": model.name,
            "bytes": model.stat().st_size,
            "sha256": artifacts.digest(model),
        },
        "port": port,
        "threads": 2,
        "memory_gib": 8,
        "socket_directory": None,
        "client_directory": str(directory / "client"),
        "client_group": os.getgid(),
    }
    config["fixture_command"] = runtime.command(config)
    artifacts.save(root / "config.json", config)
    old_config = configuration.current(root)
    candidate = {**config, "bundle": str(bundle(root, "new")), "native_compute": True}
    invitation = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "node_id": str(uuid4()),
        "model_digest": config["model_digest"],
        "engine_digest": config["binary_digest"],
        "backend_port": port,
        "backend": "metal",
        "host_system": "Darwin",
        "bridge_port": 18192,
        "token": secrets.token_urlsafe(48),
        "training_profile": None,
    }
    proof = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "code": "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED",
        "request_sha256": "1" * 64,
        "stopped": {"api": "2" * 64, "trainer": "3" * 64},
        "runtime_switched": False,
        "queue_resumed": False,
    }
    selected = configuration.prepare(
        root,
        candidate,
        source=old_config,
        verify_package=installer.verify_bundle,
        native=configuration.encoded(invitation),
    )
    raw = services.document("Darwin", services.arguments(config, root), root)
    path.write_bytes(raw)
    path.chmod(0o600)
    try:
        assert (
            actor.command(
                "bootstrap", actor.domain, str(path), read_only=False
            ).returncode
            == 0
        )
        wait_ready(root, config)
        observed = observation.observe(root)
        transfer.preflight(root, installation)
        dispatched: list[str] = []
        original = actor.command

        def command(
            *args: str, read_only: bool = True
        ) -> subprocess.CompletedProcess[bytes]:
            result = original(*args, read_only=read_only)
            if not read_only:
                dispatched.append(args[0])
            if args[0] == "bootout" and lose_ack:
                raise RuntimeError("NATIVE_FIXTURE_LOST_BOOTOUT_ACK")
            return result

        actor.command = command
        if lose_ack:
            try:
                transfer.transfer(
                    root, installation, "a" * 64, proof, observed, launchd=actor
                )
            except RuntimeError as error:
                assert str(error) == "NATIVE_FIXTURE_LOST_BOOTOUT_ACK"
            else:
                raise AssertionError("EXPECTED_LOST_ACK")
            actor.command = original
        result = transfer.transfer(
            root, installation, "a" * 64, proof, observed, launchd=actor
        )
        assert transfer.started(root) and result["installation_ready"] is False
        assert result["queue_resumed"] is False
        assert (selected / "model-transfer.plist").read_bytes() == raw
        assert (root / "previous-config.json").read_bytes() == old_config
        deadline = time.monotonic() + 20
        while len((root / "fixture-starts.jsonl").read_bytes().splitlines()) < 2:
            assert time.monotonic() < deadline
            time.sleep(0.2)
        first_starts = (root / "fixture-starts.jsonl").read_bytes()
        assert len(first_starts.splitlines()) == 2
        assert (
            transfer.transfer(
                root, installation, "a" * 64, proof, observed, launchd=actor
            )
            == result
        )
        assert (root / "fixture-starts.jsonl").read_bytes() == first_starts
        assert dispatched.count("disable") == dispatched.count("bootout") == 1
        report = {
            "owner": "advance-screening",
            "fixture_label": label,
            "code": result["code"],
            "lost_ack_tested": lose_ack,
            "old_and_new_starts": 2,
            "repeat_did_not_restart": True,
            "old_config_and_definition_preserved": True,
            "native_connection_journaled": configuration.phase(selected) == "EXPORTED",
            "sql_and_writer_proof": "SIMULATED",
            "real_qwen_or_mtls_readiness": False,
            "working_model_targeted": False,
            "installation_ready": False,
            "queue_resumed": False,
        }
    finally:
        actor.command = transfer.Launchd.command.__get__(actor)
        if not actor.absent():
            assert label.startswith("com.aelev.advance-screening.model-transfer-proof.")
            actor.disable()
            actor.bootout()
            deadline = time.monotonic() + 15
            while not transfer.closed(port) and time.monotonic() < deadline:
                time.sleep(0.2)
            assert actor.absent() and transfer.closed(port)
        assert actor.command("enable", actor.target, read_only=False).returncode == 0
        assert artifacts.digest(working) == working_sha
        services.LABEL, services.service_path = old_label, old_path
    artifacts.save(directory / "result.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--lose-bootout-ack", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.lose_bootout_ack), sort_keys=True))
