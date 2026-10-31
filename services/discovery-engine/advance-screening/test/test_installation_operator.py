"""Operator phases share identity, never overwrite legacy history or unknown data."""

import json
import os
from collections.abc import Sequence
from contextvars import Context
from pathlib import Path
from typing import Any

import pytest
from test_installation_inventory import INSTALLATION
from test_installation_preparation import MaterialEngine

from advance_screening.installation_docker import Docker
from advance_screening.installation_files import atomic
from advance_screening.installation_journal import Journal
from advance_screening.installation_migration_material import REQUIRED, SOURCES
from advance_screening.installation_operator import operation, reserve
from advance_screening.json_codec import encode

PROJECT = "existing-discovery"
IMAGE = "sha256:" + "f" * 64


def operator(tmp_path: Path) -> tuple[Docker, Path]:
    engine = MaterialEngine(tmp_path)
    docker = Docker(PROJECT, INSTALLATION, "test-engine", executor=engine)
    docker.volume("operator")
    return docker, tmp_path / "operator-state"


def legacy(docker: Docker, root: Path, *, complete: bool = True) -> Journal:
    plan: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory_sha256": "a" * 64,
        "helper_image": IMAGE,
    }
    journal = Journal(
        root / "migration-material",
        installation_id=INSTALLATION,
        role="control",
        project=PROJECT,
        daemon_id="test-engine",
        public_plan=plan,
    )
    materials: list[dict[str, Any]] = []
    for role in sorted(set(SOURCES) - {"kafka"}):
        volume = docker.volume(role)
        materials.append(
            {
                "code": "ASC_INSTALL_MIGRATION_MATERIAL_VERIFIED",
                "role": role,
                "volume": volume,
                "files": len(REQUIRED[role]),
                "bundle_sha256": "b" * 64,
                "source_changed": False,
                "runtime_switched": False,
            }
        )
    with journal.exclusive():
        journal.append("migrate", "INTENT", "ASC_INSTALL_OPERATION_STARTED")
        atomic(
            journal.root / "material-migration.json",
            encode(
                {
                    **plan,
                    "installation_id": INSTALLATION,
                    "materials": materials,
                    "runtime_switched": False,
                    "installation_ready": False,
                }
            ),
        )
        if complete:
            journal.append("migrate", "COMPLETE", "ASC_INSTALL_PHASE_VERIFIED")
    return journal


def test_initial_reservation_allows_preparation_and_migration_children(
    tmp_path: Path,
) -> None:
    docker, root = operator(tmp_path)
    assert reserve(docker, "test-engine", root) == root.resolve()
    marker = (root / "installation-role.json").read_bytes()
    (root / "migration-material").mkdir()
    assert reserve(docker, "test-engine", root) == root.resolve()
    assert (root / "installation-role.json").read_bytes() == marker


def test_operation_is_reentrant_but_excludes_an_independent_caller(
    tmp_path: Path,
) -> None:
    docker, root = operator(tmp_path)

    def independent() -> None:
        with operation(docker, "test-engine", root):
            pytest.fail("another operation acquired the same root")

    with operation(docker, "test-engine", root) as reserved:
        assert reserved == root.resolve()
        with operation(docker, "test-engine", root):
            assert (root / "operator-operation.lock").is_file()
        with pytest.raises(ValueError, match="ALREADY_RUNNING"):
            Context().run(independent)
        with (
            pytest.raises(ValueError, match="SCOPE_CONFLICT"),
            operation(docker, "other-engine", root),
        ):
            pytest.fail("nested operation changed daemon")
    with operation(docker, "test-engine", root):
        pass


def test_operation_releases_lease_after_failure(tmp_path: Path) -> None:
    docker, root = operator(tmp_path)
    with (
        pytest.raises(RuntimeError, match="interrupted"),
        operation(docker, "test-engine", root),
    ):
        raise RuntimeError("interrupted")
    with operation(docker, "test-engine", root):
        pass


@pytest.mark.parametrize("defect", ["permissions", "hardlink", "symlink", "fifo"])
def test_operation_refuses_unsafe_lock(tmp_path: Path, defect: str) -> None:
    docker, root = operator(tmp_path)
    reserve(docker, "test-engine", root)
    lock = root / "operator-operation.lock"
    original = tmp_path / "preserved-lock"
    original.write_bytes(b"preserve")
    original.chmod(0o600)
    if defect == "permissions":
        lock.write_bytes(b"preserve")
        lock.chmod(0o644)
    elif defect == "hardlink":
        os.link(original, lock)
    elif defect == "symlink":
        lock.symlink_to(original)
    else:
        os.mkfifo(lock, 0o600)
    with pytest.raises((OSError, ValueError)), operation(docker, "test-engine", root):
        pytest.fail("unsafe lock was accepted")
    assert original.read_bytes() == b"preserve"


def test_nested_operation_does_not_bypass_symlink_validation(tmp_path: Path) -> None:
    docker, root = operator(tmp_path)
    with operation(docker, "test-engine", root):
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        with (
            pytest.raises(ValueError, match="ROOT_INVALID"),
            operation(docker, "test-engine", alias),
        ):
            pytest.fail("nested operation accepted symlink")


@pytest.mark.parametrize("partial", [False, True])
def test_completed_legacy_layout_can_gain_parent_identity_without_erasing_history(
    tmp_path: Path, partial: bool
) -> None:
    docker, root = operator(tmp_path)
    old = legacy(docker, root)
    before = {path.name: path.read_bytes() for path in old.root.iterdir()}
    if partial:
        atomic(root / "owner.json", (old.root / "owner.json").read_bytes())
    reserve(docker, "test-engine", root)
    assert {path.name: path.read_bytes() for path in old.root.iterdir()} == before
    assert (root / "installation-role.json").read_bytes() == before[
        "installation-role.json"
    ]
    current = Journal(
        root,
        installation_id=INSTALLATION,
        role="control",
        project=PROJECT,
        daemon_id="test-engine",
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "phase": "configuration",
        },
    )
    with current.exclusive():
        assert current.records == []
    reserve(docker, "test-engine", root)
    assert {path.name: path.read_bytes() for path in old.root.iterdir()} == before


@pytest.mark.parametrize(
    "defect",
    [
        "unknown-root",
        "unknown-child",
        "changed-report",
        "incomplete",
        "torn-history",
        "symlink",
        "other-daemon",
    ],
)
def test_unknown_or_unconfirmed_legacy_state_is_not_adopted(
    tmp_path: Path, defect: str
) -> None:
    docker, root = operator(tmp_path)
    old = legacy(docker, root, complete=defect != "incomplete")
    if defect == "unknown-root":
        (root / "foreign-file").write_text("preserve-me")
    elif defect == "unknown-child":
        (old.root / "foreign-file").write_text("preserve-me")
    elif defect == "changed-report":
        path = old.root / "material-migration.json"
        value = json.loads(path.read_bytes())
        value["inventory_sha256"] = "c" * 64
        atomic(path, encode(value))
    elif defect == "torn-history":
        with old.path.open("ab") as stream:
            stream.write(b"unfinished")
    elif defect == "symlink":
        path = old.root / "material-migration.json"
        moved = tmp_path / "original-report"
        path.rename(moved)
        path.symlink_to(moved)
    before = old.path.read_bytes()
    with pytest.raises(ValueError):
        reserve(
            docker, "other-engine" if defect == "other-daemon" else "test-engine", root
        )
    assert not (root / "owner.json").exists()
    assert not (root / "installation-role.json").exists()
    assert old.path.read_bytes() == before


def test_foreign_operator_volume_is_rejected_before_any_root_file(
    tmp_path: Path,
) -> None:
    docker, root = operator(tmp_path)

    def inspect(arguments: Sequence[str], payload: bytes | None) -> bytes:
        assert payload is None
        if arguments[0] == "info":
            return encode({"ID": "test-engine", "OSType": "linux"})
        assert list(arguments[:2]) == ["volume", "inspect"]
        return encode({"Labels": docker.labels("operator")})

    other = Docker(
        PROJECT,
        "d662c1e8-5279-4d1a-ad4c-e1c12f4eac54",
        "test-engine",
        executor=inspect,
    )
    with pytest.raises(ValueError, match="FOREIGN"):
        reserve(other, "test-engine", root)
    assert not root.exists()
