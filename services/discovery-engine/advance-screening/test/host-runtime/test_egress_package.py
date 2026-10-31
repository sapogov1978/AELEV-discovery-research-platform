"""Pinned operator acquisition is cold, scoped, resumable and manifest checked."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_egress_package as package  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
IMAGE = "sha256:" + "a" * 64


def archive(files: dict[str, bytes], *, special: str | None = None) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as stream:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size, item.mode = len(content), 0o644
            if name == special:
                item.type, item.linkname = tarfile.SYMTYPE, "/private"
            stream.addfile(item, io.BytesIO(content))
    return output.getvalue()


@pytest.fixture
def fixture(tmp_path: Path) -> dict[str, Any]:
    content = {
        name: ("# public fixture " + name + "\n").encode() for name in package.MODULES
    }
    content["renewal.sha256"] = "".join(
        hashlib.sha256(content[name]).hexdigest() + "  " + name + "\n"
        for name in package.MODULES
    ).encode()
    client = Mock(
        spec=RecoveryOperator,
        cache=tmp_path,
        project="fixture",
        daemon="fixture-engine",
    )
    calls: list[list[str]] = []
    shell: dict[str, Any] = {}
    lost = [False]
    config: dict[str, Any] = {"Labels": {"io.aelev.egress.renewal-interface": "1"}}

    def command(*arguments: str) -> bytes:
        args = list(arguments)
        calls.append(args)
        if args[0] == "info":
            return b"fixture-engine\n"
        if args[:2] == ["image", "inspect"]:
            return json.dumps({"Id": IMAGE, "Config": config}).encode()
        if args[0] == "ps":
            return (shell.get("Id", "") + ("\n" if shell else "")).encode()
        if args[0] == "create":
            shell.update(
                {
                    "Id": "b" * 64,
                    "Name": "/" + args[args.index("--name") + 1],
                    "Image": IMAGE,
                    "Config": {
                        "Labels": {
                            **config["Labels"],
                            **dict(
                                args[i + 1].split("=", 1)
                                for i, a in enumerate(args)
                                if a == "--label"
                            ),
                        }
                    },
                    "State": {"Status": "created"},
                    "Mounts": [],
                    "HostConfig": {"ReadonlyRootfs": True, "NetworkMode": "none"},
                }
            )
            if lost[0]:
                lost[0] = False
                raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")
            return shell["Id"].encode()
        if args[:2] == ["container", "inspect"]:
            return json.dumps(shell).encode()
        assert args[0] == "cp"
        return archive(content)

    client.command.side_effect = command
    return dict(
        client=client, files=content, calls=calls, shell=shell, lost=lost, config=config
    )


def acquire(data: dict[str, Any]) -> tuple[str, Path, dict[str, str]]:
    return package.acquire(data["client"], INSTALLATION, IMAGE)


def test_cold_artifact_acquisition_and_repeat_never_run_provider(
    fixture: dict[str, Any],
) -> None:
    identifier, root, modules = acquire(fixture)
    assert identifier == IMAGE and set(modules) == set(package.MODULES)
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
    count = len(fixture["calls"])
    assert acquire(fixture) == (identifier, root, modules)
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()
    } == before
    assert not any(
        args[0] in {"create", "cp", "pull"} for args in fixture["calls"][count:]
    )
    assert sum(args[0] == "create" for args in fixture["calls"]) == 1
    assert not any(
        args[0] in {"run", "start", "restart", "exec", "rm"}
        for args in fixture["calls"]
    )
    assert all("--mount" not in args for args in fixture["calls"])


def test_verified_reader_can_be_used_with_docker_offline(
    fixture: dict[str, Any],
) -> None:
    identifier, root, modules = acquire(fixture)
    fixture["client"].command.side_effect = AssertionError("Docker must remain unused")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
    assert package.cached(fixture["client"], INSTALLATION, identifier) == (
        root,
        modules,
    )
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()
    } == before


def test_lost_create_reply_reuses_same_cold_shell(fixture: dict[str, Any]) -> None:
    fixture["lost"][0] = True
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        acquire(fixture)
    assert acquire(fixture)[0] == IMAGE
    assert sum(args[0] == "create" for args in fixture["calls"]) == 1


def test_interrupted_module_prefix_is_preserved_and_repeat_stays_valid(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = package.publish
    failed = [False]

    def interrupted(path: Path, data: bytes) -> None:
        if path.name == "renewal.py" and not failed[0]:
            failed[0] = True
            temporary = path.with_name(path.name + ".pending")
            temporary.write_bytes(data[:5])
            temporary.chmod(0o600)
            raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")
        original(path, data)

    monkeypatch.setattr(package, "publish", interrupted)
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        acquire(fixture)
    selected = acquire(fixture)
    assert acquire(fixture) == selected
    retained = list(selected[1].glob("renewal.py.partial-*"))
    assert (
        len(retained) == 1
        and retained[0].read_bytes() == fixture["files"]["renewal.py"][:5]
    )
    assert sum(args[0] == "create" for args in fixture["calls"]) == 1


def test_lost_final_receipt_reply_does_not_reexport_or_start_anything(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = package.publish
    failed = [False]

    def lost(path: Path, data: bytes) -> None:
        original(path, data)
        if path.name == "release.json" and not failed[0]:
            failed[0] = True
            raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")

    monkeypatch.setattr(package, "publish", lost)
    with pytest.raises(ValueError):
        acquire(fixture)
    acquire(fixture)
    assert sum(args[0] == "cp" for args in fixture["calls"]) == 1


@pytest.mark.parametrize("case", ["source", "extra", "manifest", "receipt"])
def test_changed_complete_cache_is_not_replaced(
    fixture: dict[str, Any], case: str
) -> None:
    _, root, _ = acquire(fixture)
    target = (
        root
        / {
            "source": "renewal.py",
            "extra": "fcntl.py",
            "manifest": "renewal.sha256",
            "receipt": "release.json",
        }[case]
    )
    target.write_bytes(b"foreign")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    with pytest.raises(ValueError):
        acquire(fixture)
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX special-file guard")
def test_fifo_in_a_complete_cache_is_rejected_without_blocking(
    fixture: dict[str, Any],
) -> None:
    _, root, _ = acquire(fixture)
    path = root / "renewal.py"
    path.unlink()
    os.mkfifo(path, 0o600)
    with pytest.raises(ValueError, match="SOURCE_UNSAFE"):
        acquire(fixture)


@pytest.mark.parametrize("case", ["old", "volume"])
def test_untrusted_image_is_rejected_before_container_creation(
    fixture: dict[str, Any], case: str
) -> None:
    if case == "old":
        fixture["config"]["Labels"] = {}
    else:
        fixture["config"]["Volumes"] = {"/private": {}}
    with pytest.raises(ValueError, match="PROTOCOL_MISMATCH"):
        acquire(fixture)
    assert not fixture["shell"]


@pytest.mark.parametrize("case", ["path", "link", "extra", "manifest", "missing"])
def test_tar_cannot_add_paths_or_unverified_modules(
    fixture: dict[str, Any], case: str
) -> None:
    files = dict(fixture["files"])
    special = None
    if case in {"path", "extra"}:
        files["../private" if case == "path" else "fcntl.py"] = b"unsafe"
    elif case == "link":
        special = "renewal.py"
    elif case == "manifest":
        files["renewal.sha256"] = b"invalid\n"
    else:
        files.pop("provision.py")
    with pytest.raises(ValueError):
        package.unpack(archive(files, special=special))
