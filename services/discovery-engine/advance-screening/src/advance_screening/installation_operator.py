"""One operator root across preparation and immutable migration revisions."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import stat
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, cast

from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_files import atomic
from .installation_journal import Journal, load
from .installation_material import FILES, existing
from .installation_migration_material import SOURCES

LEGACY_FILES = {
    "owner.json",
    "installation-role.json",
    "installation.lock",
    "deployment-binding.json",
    "installation-history.jsonl",
    "material-migration.json",
}

_OPERATION: ContextVar[tuple[str, str, str, str, int, int] | None] = ContextVar(
    "asc_installation_operation", default=None
)


def observe(
    docker: Docker,
    phase: str,
    action: Callable[[], dict[str, Any]],
    confirm: Callable[[], None],
) -> dict[str, Any]:
    """Share the existing workflow's bounded observation, not its child attempts."""
    deadline = time.monotonic() + 1800
    state = "VERIFY_OR_APPLY"
    while True:
        logging.getLogger(__name__).info(
            "%s",
            json.dumps({"owner": "advance-screening", "phase": phase, "state": state}),
        )
        docker.wait_idle(timeout=max(0, deadline - time.monotonic()))
        confirm()
        try:
            return action()
        except ValueError as error:
            if (
                str(error) != "ASC_INSTALL_TASK_STILL_RUNNING"
                or time.monotonic() >= deadline
            ):
                raise
            state = "OBSERVING_SAME_HELPER"


@contextmanager
def operation(docker: Docker, daemon_id: str, root: Path) -> Generator[Path]:
    """One synchronous owner operation, including nested canonical stages."""
    if root.is_symlink() or any(parent.is_symlink() for parent in root.parents):
        raise ValueError("ASC_INSTALL_OPERATOR_ROOT_INVALID")
    scope = (
        docker.installation_id,
        docker.project,
        daemon_id,
        str(root.resolve()),
        os.getpid(),
        threading.get_ident(),
    )
    active = _OPERATION.get()
    if active is not None:
        if active != scope:
            raise ValueError("ASC_INSTALL_OPERATOR_SCOPE_CONFLICT")
        yield root
        return
    root = reserve(docker, daemon_id, root)
    descriptor = os.open(
        root / "operator-operation.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("ASC_INSTALL_OPERATOR_LOCK_INVALID")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ASC_INSTALL_OPERATOR_ALREADY_RUNNING") from None
        token = _OPERATION.set(scope)
        try:
            yield root
        finally:
            _OPERATION.reset(token)
    finally:
        os.close(descriptor)


def legacy_plan(root: Path, docker: Docker) -> dict[str, Any]:
    """Validate only the already shipped, completed credential-staging layout."""
    if (
        root.is_symlink()
        or not root.is_dir()
        or {p.name for p in root.iterdir()} != LEGACY_FILES
    ):
        raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_LAYOUT_INVALID")
    for name in LEGACY_FILES:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_LAYOUT_INVALID")
        existing(path, 0o600)
    raw = load(root / "material-migration.json")
    if not isinstance(raw, dict):
        raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
    report = cast(dict[str, Any], raw)
    if (
        set(report)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "inventory_sha256",
            "helper_image",
            "materials",
            "runtime_switched",
            "installation_ready",
        }
        or report["owner"] != "advance-screening"
        or type(report["schema_version"]) is not int
        or report["schema_version"] != 1
        or report["installation_id"] != docker.installation_id
        or report["runtime_switched"] is not False
        or report["installation_ready"] is not False
        or not isinstance(report["helper_image"], str)
        or re.fullmatch(r"sha256:[a-f0-9]{64}", report["helper_image"]) is None
        or not isinstance(report["inventory_sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", report["inventory_sha256"]) is None
    ):
        raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
    raw_materials: Any = report["materials"]
    if not isinstance(raw_materials, list):
        raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
    materials = cast(list[Any], raw_materials)
    roles: set[str] = set()
    for raw_material in materials:
        if not isinstance(raw_material, dict):
            raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
        material = cast(dict[str, Any], raw_material)
        if (
            set(material)
            != {
                "code",
                "role",
                "volume",
                "files",
                "bundle_sha256",
                "source_changed",
                "runtime_switched",
            }
            or material["code"] != "ASC_INSTALL_MIGRATION_MATERIAL_VERIFIED"
            or not isinstance(material["role"], str)
            or material["role"] not in SOURCES
            or material["role"] in roles
            or type(material["files"]) is not int
            or not 0 < material["files"] <= len(FILES[material["role"]])
            or material["volume"] != docker.resource_name(material["role"])
            or not isinstance(material["bundle_sha256"], str)
            or re.fullmatch(r"[a-f0-9]{64}", material["bundle_sha256"]) is None
            or material["source_changed"] is not False
            or material["runtime_switched"] is not False
        ):
            raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
        docker.require_owned("volume", material["volume"], material["role"])
        roles.add(material["role"])
    if roles not in (set(SOURCES), set(SOURCES) - {"kafka"}):
        raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_REPORT_INVALID")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory_sha256": report["inventory_sha256"],
        "helper_image": report["helper_image"],
    }


def reserve(docker: Docker, daemon_id: str, root: Path) -> Path:
    """Reserve an empty root or verify the exact owned predecessor before upgrade."""
    docker.require_owned("volume", docker.resource_name("operator"), "operator")
    if (
        root.is_symlink()
        or any(parent.is_symlink() for parent in root.parents)
        or root.exists()
        and not root.is_dir()
    ):
        raise ValueError("ASC_INSTALL_OPERATOR_ROOT_INVALID")
    if (
        not root.exists()
        or not any(root.iterdir())
        or (root / "installation-role.json").exists()
    ):
        return reserve_root(root, "installer-control", docker.installation_id)
    names = {p.name for p in root.iterdir()}
    if names <= {"owner.json"}:
        return reserve_root(root, "installer-control", docker.installation_id)
    if not {"migration-material"} <= names <= {"migration-material", "owner.json"}:
        raise ValueError("ASC_INSTALL_OPERATOR_UNKNOWN_ROOT_PRESERVED")
    legacy = root / "migration-material"
    journal = Journal(
        legacy,
        installation_id=docker.installation_id,
        role="control",
        project=docker.project,
        daemon_id=daemon_id,
        public_plan=legacy_plan(legacy, docker),
    )
    with journal.exclusive():
        if (
            not journal.records
            or any(record["phase"] != "migrate" for record in journal.records)
            or journal.records[-1]["result"] != "COMPLETE"
        ):
            raise ValueError("ASC_INSTALL_OPERATOR_LEGACY_NOT_COMPLETE")
        # Copy the canonical markers already validated by reserve_root/Journal;
        # never invent a second owner-marker format or erase the old history.
        for name in ("owner.json", "installation-role.json"):
            raw = existing(legacy / name, 0o600)
            destination = root / name
            if destination.exists() or destination.is_symlink():
                if existing(destination, 0o600) != raw:
                    raise ValueError("ASC_INSTALL_OPERATOR_ROOT_BINDING_CHANGED")
            else:
                atomic(destination, raw)
    return reserve_root(root, "installer-control", docker.installation_id)
