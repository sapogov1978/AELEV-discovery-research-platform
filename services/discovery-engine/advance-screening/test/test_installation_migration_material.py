"""Migration copies exact own credentials without switching a working process."""

import base64
import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_installation_inventory import INSTALLATION, fixture

from advance_screening import installation_migration_material as migration
from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import container

IMAGE = "sha256:" + "f" * 64


def credentials(tmp_path: Path, role: str = "database") -> Path:
    root = (tmp_path / role).resolve()
    root.mkdir(mode=0o700)
    for name in migration.REQUIRED[role]:
        path = root / name
        path.write_bytes(("fixture-only-" + name).encode())
        path.chmod(0o600 if name in {"url", "client.key"} else 0o644)
    return root


def test_export_copies_only_fixed_filenames_without_rewriting(tmp_path: Path) -> None:
    root = credentials(tmp_path)
    (root / "unrelated-admin-password").write_bytes(b"do-not-copy")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    result = json.loads(migration.export(root, "database", INSTALLATION))
    assert result["installation_id"] == INSTALLATION
    assert set(result["files"]) == migration.REQUIRED["database"]
    assert {k: base64.b64decode(v) for k, v in result["files"].items()} == {
        k: before[k] for k in migration.REQUIRED["database"]
    }
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    assert "do-not-copy" not in json.dumps(result)


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "symlink",
        "fifo",
        "world-readable",
        "writable",
        "oversize",
        "hardlink",
    ],
)
def test_unsafe_sources_fail_without_modification(tmp_path: Path, defect: str) -> None:
    root = credentials(tmp_path)
    path = root / "client.key"
    if defect in {"missing", "symlink", "fifo"}:
        path.unlink()
    if defect == "symlink":
        path.symlink_to(root / "client.crt")
    elif defect == "fifo":
        os.mkfifo(path, 0o600)
    elif defect == "world-readable":
        path.chmod(0o644)
    elif defect == "writable":
        path.chmod(0o620)
    elif defect == "oversize":
        path.write_bytes(b"x" * (256 * 1024 + 1))
    elif defect == "hardlink":
        os.link(path, root / "extra-key")
    with pytest.raises(ValueError, match="ASC_INSTALL_MIGRATION_"):
        migration.export(root, "database", INSTALLATION)


def test_rotation_between_passes_is_not_acknowledged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = credentials(tmp_path)
    original = migration.read_file
    calls = 0

    def rotating(path: Path) -> bytes:
        nonlocal calls
        calls += 1
        raw = original(path)
        if calls == len(migration.REQUIRED["database"]):
            (root / "client.key").write_bytes(b"rotated-fixture")
        return raw

    monkeypatch.setattr(migration, "read_file", rotating)
    with pytest.raises(ValueError, match="FILE_CHANGED"):
        migration.export(root, "database", INSTALLATION)


def source() -> tuple[dict[str, Any], dict[str, Any]]:
    _, request, records, _ = fixture()
    target = next(t for t in request["targets"] if t["role"] == "api")
    record = records[target["container_id"]]
    record["Config"]["User"] = "10001:10001"
    record["HostConfig"]["GroupAdd"] = ["501"]
    return record, container(record, target, request["project"])


def test_source_helper_has_only_read_only_exact_mounts_and_no_network() -> None:
    record, snapshot = source()
    calls: list[list[str]] = []

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        args = list(arguments)
        calls.append(args)
        assert payload is None
        if args[0] == "info":
            return b'{"ID":"engine","OSType":"linux"}'
        if args[0] == "container":
            return json.dumps(record).encode()
        assert args[0] == "run"
        return b"private-captured-result"

    docker = Docker("existing-discovery", INSTALLATION, "engine", executor=execute)
    before = copy.deepcopy(record)
    result = docker.read_material(snapshot, image_id=IMAGE, role="database")
    assert result == b"private-captured-result"
    command = next(c for c in calls if c[0] == "run")
    assert command[command.index("--volumes-from") + 1] == record["Id"] + ":ro"
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--user") + 1] == "10001:10001"
    assert command[command.index("--group-add") + 1] == "501"
    assert "--mount" not in command and "--privileged" not in command
    assert "--cap-add" not in command and "docker.sock" not in " ".join(command)
    assert record == before


@pytest.mark.parametrize(
    "defect", ["changed", "missing-mount", "named-group", "root-user", "restart"]
)
def test_source_changes_and_unbounded_permissions_are_rejected(defect: str) -> None:
    record, snapshot = source()
    runs = 0
    if defect == "changed":
        record["State"]["StartedAt"] = "changed"
    elif defect == "missing-mount":
        record["Mounts"] = []
        target = {k: snapshot[k] for k in ("role", "container_id", "image_id")}
        snapshot = container(record, target, "existing-discovery")
    elif defect == "named-group":
        record["HostConfig"]["GroupAdd"] = ["docker"]
    elif defect == "root-user":
        record["Config"]["User"] = "0:0"

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        nonlocal runs
        if arguments[0] == "info":
            return b'{"ID":"engine","OSType":"linux"}'
        if arguments[0] == "container":
            return json.dumps(record).encode()
        runs += 1
        if defect == "restart":
            record["State"]["StartedAt"] = "changed"
        return b"discarded-result"

    docker = Docker("existing-discovery", INSTALLATION, "engine", executor=execute)
    with pytest.raises(ValueError, match="ASC_INSTALL_MIGRATION_"):
        docker.read_material(snapshot, image_id=IMAGE, role="database")
    assert runs == (1 if defect == "restart" else 0)


def test_transfer_uses_nonreplacing_seed_and_verifies_exact_bytes(
    tmp_path: Path,
) -> None:
    root = credentials(tmp_path)
    raw = migration.export(root, "database", INSTALLATION)
    calls: list[dict[str, Any]] = []

    class Destination:
        installation_id = INSTALLATION

        def read_material(self, *args: Any, **kwargs: Any) -> bytes:
            return raw

        def volume(self, role: str) -> str:
            assert role == "database"
            return "owned-database"

        def task(self, **kwargs: Any) -> bytes:
            calls.append(kwargs)
            if kwargs["arguments"][0] == "verify":
                return b'{"ready":true,"code":"ASC_INSTALL_MATERIAL_READY"}'
            return b""

    from typing import cast

    result = migration.transfer(
        cast(Docker, Destination()), {}, image_id=IMAGE, role="database"
    )
    assert result["runtime_switched"] is False
    assert b"fixture-only" not in json.dumps(result).encode()
    assert [c["arguments"][0] for c in calls] == ["initialize", "seed", "verify"]
    assert "--replace" not in calls[1]["arguments"]
    assert calls[1]["payload"] == calls[2]["payload"] == raw
    assert calls[2]["volumes"][0][-1] is True
