"""Native offline preparation and interrupted-application invariants."""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_installation_state as state  # noqa: E402
import asc_host_services as services  # noqa: E402


@pytest.fixture
def installation(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = artifacts.owner_root(tmp_path / "native")
    artifacts.api_key(root)
    binary = root / "releases/engine/llama-server"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"synthetic engine")
    model = root / "weights/model.gguf"
    model.parent.mkdir()
    model.write_bytes(b"synthetic model")
    package = root / "bundles/staging"
    package.mkdir(parents=True)
    artifacts.save(
        package / "package.json",
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "files": {},
        },
    )
    digest = artifacts.digest(package / "package.json")
    package.rename(package.parent / digest)
    value: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "host": {"system": "Darwin", "architecture": "arm64", "gpus": []},
        "selection": {"backend": "metal", "devices": []},
        "binary": str(binary),
        "binary_digest": artifacts.digest(binary),
        "bundle": str(package.parent / digest),
        "model": str(model),
        "model_digest": artifacts.digest(model),
        "api_key": str(root / "api.key"),
        "model_identity": {
            "file": model.name,
            "bytes": model.stat().st_size,
            "sha256": artifacts.digest(model),
        },
        "port": 18189,
    }
    artifacts.save(root / "config.json", {**value, "port": 18000})
    return root, value


def prepare(root: Path, value: dict[str, Any]) -> Path:
    return state.prepare(
        root, value, source=state.current(root), verify_package=installer.verify_bundle
    )


def apply(root: Path, operation: Path, **kwargs: Any) -> dict[str, Any]:
    return state.apply(
        root,
        operation,
        require_stopped=kwargs.get("stopped", lambda: None),
        require_idle=kwargs.get("idle", lambda: None),
        exports=kwargs.get("exports", lambda _: None),
        verify_package=installer.verify_bundle,
    )


def test_prepare_preserves_live_configuration_and_exports(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    source = state.current(root)
    artifacts.save(root / "connection.json", {"port": 18000})
    connection = artifacts.read_private(root / "connection.json")
    operation = prepare(root, value)
    assert state.current(root) == source
    assert artifacts.read_private(root / "connection.json") == connection
    assert not (root / "previous-config.json").exists()
    assert state.phase(operation) == "PREPARED"
    assert prepare(root, value) == operation


@pytest.mark.parametrize("guard", ["stopped", "idle"])
def test_failed_guard_never_changes_live_files(
    installation: tuple[Path, dict[str, Any]], guard: str
) -> None:
    root, value = installation
    source = state.current(root)
    operation = prepare(root, value)
    exports = Mock()
    with pytest.raises(ValueError, match="GUARD"):
        apply(
            root,
            operation,
            exports=exports,
            **{guard: Mock(side_effect=ValueError("GUARD"))},
        )
    assert state.current(root) == source
    assert not (root / "previous-config.json").exists()
    assert state.phase(operation) == "PREPARED"
    exports.assert_not_called()


def test_live_runtime_lease_blocks_apply(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    source = state.current(root)
    operation = prepare(root, value)
    with artifacts.instance_lock(root, "runtime.lock"), pytest.raises(
        ValueError, match="QUIESCENCE"
    ):
        apply(root, operation)
    assert state.current(root) == source


def test_other_process_runtime_lease_blocks_apply(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    source = state.current(root)
    operation = prepare(root, value)
    script = (
        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[2]); "
        "import asc_host_artifacts as a; "
        "\nwith a.instance_lock(Path(sys.argv[1]), 'runtime.lock'):"
        "\n print('LOCKED', flush=True); sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-B", "-c", script, str(root), str(installer.HERE)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=artifacts.child_environment(),
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline() == b"LOCKED\n"
        with pytest.raises(ValueError, match="QUIESCENCE"):
            apply(root, operation)
        assert state.current(root) == source
    finally:
        child.communicate(b"\n", timeout=10)
    assert child.returncode == 0
    apply(root, operation)
    assert state.current(root) == state.encoded(value)


def test_apply_keeps_exact_old_bytes_and_repeats_without_exports(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    initial = state.current(root)
    assert initial is not None
    original = b"  " + initial + b"\n"
    artifacts.save(root / "previous-config.json", {"older": True})
    older = artifacts.read_private(root / "previous-config.json")
    (root / "config.json").write_bytes(original)
    operation = prepare(root, value)
    exports = Mock()
    assert apply(root, operation, exports=exports) == value
    assert state.current(root) == state.encoded(value)
    assert artifacts.read_private(root / "previous-config.json") == original
    record, source, _ = state.load(operation, root)
    assert source == original
    assert base64.b64decode(record["previous"]) == older
    assert apply(root, operation, exports=exports) == value
    exports.assert_called_once_with(value)
    assert state.phase(operation) == "EXPORTED"


def test_export_failure_resumes_without_losing_previous(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    original = state.current(root)
    operation = prepare(root, value)
    with pytest.raises(RuntimeError, match="EXPORT"):
        apply(root, operation, exports=Mock(side_effect=RuntimeError("EXPORT")))
    assert state.phase(operation) == "CONFIGURED"
    assert state.current(root) == state.encoded(value)
    exports = Mock()
    apply(root, operation, exports=exports)
    exports.assert_called_once_with(value)
    assert artifacts.read_private(root / "previous-config.json") == original


@pytest.mark.parametrize("interrupted_file", ["previous-config.json", "config.json"])
def test_lost_write_ack_is_reconciled(
    installation: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    interrupted_file: str,
) -> None:
    root, value = installation
    original = state.current(root)
    operation = prepare(root, value)
    replace = state.replace

    def interrupted(path: Path, before: bytes | None, after: bytes) -> None:
        replace(path, before, after)
        if path.name == interrupted_file:
            raise RuntimeError("INTERRUPTED")

    monkeypatch.setattr(state, "replace", interrupted)
    with pytest.raises(RuntimeError, match="INTERRUPTED"):
        apply(root, operation)
    assert state.phase(operation) == "CONFIG_INTENT"
    monkeypatch.setattr(state, "replace", replace)
    apply(root, operation)
    assert artifacts.read_private(root / "previous-config.json") == original
    assert state.current(root) == state.encoded(value)


@pytest.mark.parametrize(
    "drift",
    ["config", "key", "binary", "model", "package", "previous", "record", "selection"],
)
def test_drift_fails_closed(
    installation: tuple[Path, dict[str, Any]], drift: str
) -> None:
    root, value = installation
    operation = prepare(root, value)
    if drift == "config":
        artifacts.save(root / "config.json", {"other": True})
    elif drift == "key":
        (root / "api.key").write_bytes(b"different synthetic key")
    elif drift in {"binary", "model"}:
        Path(value[drift]).write_bytes(b"changed")
    elif drift == "package":
        artifacts.save(
            Path(value["bundle"]) / "package.json",
            {"owner": "other", "schema_version": 1, "files": {}},
        )
    elif drift == "previous":
        artifacts.save(root / "previous-config.json", {"foreign": True})
    elif drift == "record":
        artifacts.save(operation / "intent.json", {"foreign": True})
    else:
        artifacts.save(
            root / "installation-generations/current.json", {"generation": "f" * 64}
        )
    before = state.current(root)
    exports = Mock()
    with pytest.raises((ValueError, FileNotFoundError)):
        apply(root, operation, exports=exports)
    assert state.current(root) == before
    exports.assert_not_called()


def test_unfinished_different_generation_is_preserved(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    operation = prepare(root, value)
    with pytest.raises(ValueError, match="PENDING_PRESERVED"):
        prepare(root, {**value, "port": 19000})
    assert state.selected(root) == operation


@pytest.mark.parametrize("compute", [False, True])
def test_prepare_only_install_does_not_start_or_export(
    installation: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    compute: bool,
) -> None:
    root, value = installation
    source = state.current(root)
    monkeypatch.setattr(installer.hardware, "inspect", lambda: value["host"])
    monkeypatch.setattr(
        installer.hardware, "select_backend", lambda *_: value["selection"]
    )
    monkeypatch.setattr(installer, "docker_context", lambda: "desktop-linux")
    monkeypatch.setattr(installer, "ensure_tools", lambda *_: "cmake")
    monkeypatch.setattr(
        installer,
        "package",
        lambda *_: (Path(value["bundle"]), {"models": [value["model_identity"]]}),
    )
    monkeypatch.setattr(
        installer,
        "reusable_engine",
        lambda *_: {"binary": value["binary"], "binary_digest": value["binary_digest"]},
    )
    monkeypatch.setattr(
        installer.artifacts, "fetch_model", lambda *_: Path(value["model"])
    )
    start = Mock()
    export = Mock()
    monkeypatch.setattr(installer.services, "start", start)
    monkeypatch.setattr(installer.client_export, "prepare", export)
    monkeypatch.setattr(installer, "event", Mock())
    args = argparse.Namespace(
        root=root,
        backend="auto",
        model_directory=None,
        port=18189,
        threads=2,
        memory_gib=8,
        client_directory=root / "clients",
        no_start=False,
        prepare_only=True,
        compute_request=root / "request.json" if compute else None,
    )
    if compute:
        import asc_host_compute

        prepare_compute = Mock(
            side_effect=ValueError("ASC_INSTALL_COMPUTE_SCOPED_FIXTURE")
        )
        monkeypatch.setattr(asc_host_compute, "prepare", prepare_compute)
        with pytest.raises(ValueError, match="COMPUTE_SCOPED_FIXTURE"):
            installer.install(
                args, compute_scope=("fixture-daemon", "sha256:" + "a" * 64, "c" * 64)
            )
        assert prepare_compute.call_args.kwargs["expected_scope"] == (
            "fixture-daemon",
            "sha256:" + "a" * 64,
            "c" * 64,
        )
        assert prepare_compute.call_args.args[2] == args.compute_request
    else:
        installer.install(args)
    assert state.current(root) == source
    assert not (root / "connection.json").exists()
    start.assert_not_called()
    export.assert_not_called()


def test_apply_prepared_uses_frozen_target_without_rebuilding(
    installation: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, value = installation
    value.update(socket_directory=None, client_directory=str(root / "clients"))
    operation = prepare(root, value)
    monkeypatch.setattr(installer, "event", Mock())
    monkeypatch.setattr(installer.services, "require_stopped", Mock())
    start, export = Mock(), Mock()
    monkeypatch.setattr(installer.services, "start", start)
    monkeypatch.setattr(installer.client_export, "prepare", export)
    import asc_host_learning

    monkeypatch.setattr(asc_host_learning, "prepare", Mock())
    monkeypatch.setattr(
        installer, "package", Mock(side_effect=AssertionError("no rebuild"))
    )
    installer.apply_prepared(root, no_start=True)
    assert state.phase(operation) == "EXPORTED"
    assert state.current(root) == state.encoded(value)
    assert (
        json.loads(artifacts.read_private(root / "connection.json"))["port"]
        == value["port"]
    )
    start.assert_not_called()
    export.assert_called_once_with(value, root)


@pytest.mark.parametrize(
    "enabled,task_state",
    [(True, "Ready"), (True, "Running"), (False, "Running"), (False, "Disabled")],
)
def test_windows_requires_disabled_owned_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool, task_state: str
) -> None:
    xml = services.task_document(
        ["python", "runtime.py"], tmp_path, "synthetic-user"
    ).decode("utf-16")
    raw = json.dumps(
        {"present": True, "enabled": enabled, "state": task_state, "xml": xml}
    ).encode()
    monkeypatch.setattr(
        services.subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 0, raw, b"")),
    )
    if not enabled and task_state == "Disabled":
        services.require_stopped({"host": {"system": "Windows"}}, tmp_path)
    else:
        with pytest.raises(ValueError, match="QUIESCENCE"):
            services.require_stopped({"host": {"system": "Windows"}}, tmp_path)


@pytest.mark.parametrize("system", ["Darwin", "Linux", "Windows"])
def test_start_never_mutates_or_ends_live_predecessor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    monkeypatch.setattr(
        services, "require_stopped", Mock(side_effect=ValueError("QUIESCENCE"))
    )
    run = Mock(side_effect=AssertionError("must not change scheduler"))
    monkeypatch.setattr(services.subprocess, "run", run)
    with pytest.raises(ValueError, match="QUIESCENCE"):
        services.start({"host": {"system": system}}, tmp_path)
    run.assert_not_called()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "oversize", "public"])
def test_private_reader_rejects_unsafe_sources(tmp_path: Path, kind: str) -> None:
    import os

    path = tmp_path / "private.json"
    target = tmp_path / "source"
    target.write_bytes(b"fixture")
    target.chmod(0o600)
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "hardlink":
        os.link(target, path)
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.write_bytes(b"fixture")
        path.chmod(0o644 if kind == "public" else 0o600)
    with pytest.raises(ValueError, match="PRIVATE_OWNED_ARTIFACT"):
        artifacts.read_private(path, 1 if kind == "oversize" else 4096)


def test_preparation_retains_replaced_generation(
    installation: tuple[Path, dict[str, Any]],
) -> None:
    root, value = installation
    first = prepare(root, value)
    apply(root, first)
    original_record = artifacts.read_private(first / "intent.json")
    second = prepare(root, {**value, "port": 19000})
    assert second != first
    apply(root, second)
    assert artifacts.read_private(first / "intent.json") == original_record
    assert artifacts.read_private(root / "previous-config.json") == state.encoded(value)


@pytest.mark.parametrize(
    "system,outputs,allowed",
    [
        (
            "Darwin",
            [
                (
                    113,
                    b"",
                    ('Could not find service "' + services.LABEL + '"').encode(),
                ),
                (0, b"domain", b""),
            ],
            True,
        ),
        ("Darwin", [(0, b"loaded", b"")], False),
        ("Darwin", [(113, b"", b"permission denied")], False),
        (
            "Linux",
            [
                (
                    0,
                    b"LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n",
                    b"",
                )
            ],
            True,
        ),
        (
            "Linux",
            [(4, b"LoadState=not-found\nActiveState=inactive\nUnitFileState=\n", b"")],
            True,
        ),
        (
            "Linux",
            [
                (
                    0,
                    b"LoadState=loaded\nActiveState=inactive\nUnitFileState=enabled\n",
                    b"",
                )
            ],
            False,
        ),
        (
            "Linux",
            [
                (
                    0,
                    b"LoadState=loaded\nActiveState=active\nUnitFileState=disabled\n",
                    b"",
                )
            ],
            False,
        ),
        ("Linux", [(1, b"", b"bus unavailable")], False),
        ("Windows", [(0, b'{"present":false}', b"")], True),
        ("Windows", [(0, b'{"present":0}', b"")], False),
        ("Windows", [(1, b"", b"denied")], False),
    ],
)
def test_scheduler_quiescence_is_not_inferred_from_query_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    outputs: list[tuple[int, bytes, bytes]],
    allowed: bool,
) -> None:
    monkeypatch.setattr(services, "service_path", lambda _: None)
    monkeypatch.setattr(services, "user_id", lambda: 501)
    runner = Mock(
        side_effect=[
            subprocess.CompletedProcess([], code, out, err)
            for code, out, err in outputs
        ]
    )
    monkeypatch.setattr(services.subprocess, "run", runner)
    if allowed:
        services.require_stopped({"host": {"system": system}}, tmp_path)
    else:
        with pytest.raises(ValueError):
            services.require_stopped({"host": {"system": system}}, tmp_path)
    assert all(
        call.args[0][1] not in {"bootout", "disable", "restart", "/End", "/Delete"}
        for call in runner.call_args_list
    )
