"""Explicit, recoverable migration of public dependency files only."""

from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
from pathlib import Path

if __package__:
    from . import infrastructure_dependency as dependency
else:
    import infrastructure_dependency as dependency

TERMINAL = {"APPLIED", "ROLLED_BACK"}


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def atomic_write(path: Path, content: bytes, mode: int = 0o600) -> None:
    dependency.no_links(path)
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for parent in reversed(missing):
        parent.mkdir()
        sync_directory(parent.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".dependency-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.chmod(temporary, mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path: Path, value: dict) -> None:
    atomic_write(path, (json.dumps(value, indent=2) + "\n").encode())


def update_public_mode(path: Path, mode: int) -> None:
    """Persist a journaled mode change without replacing unchanged public bytes."""
    with path.open("rb") as stream:
        target = stream.fileno() if os.chmod in os.supports_fd else path
        os.chmod(target, mode)
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def inventory(lock: dict) -> dict:
    result = {}
    for name, record in lock["files"].items():
        relative = dependency.relative_path(lock, name)
        parts = Path(relative).parts
        if (
            any(part in {"runtime", ".git", ".codex", "graphify-out"} for part in parts)
            or any(part.startswith(".env") and part != ".env.example" for part in parts)
            or ("secrets" in parts and parts[-1] not in {"README.md", "USER_MANUAL.md"})
        ):
            raise ValueError("INFRASTRUCTURE_UPGRADE_PRIVATE_PATH")
        result[relative] = record
    return result


def snapshot(path: Path) -> dict | None:
    dependency.no_links(path)
    if not path.exists():
        return None
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError("INFRASTRUCTURE_UPGRADE_SOURCE_TYPE_INVALID")
    return {
        "content": base64.b64encode(path.read_bytes()).decode("ascii"),
        "mode": stat.S_IMODE(metadata.st_mode),
    }


def content(value: dict) -> bytes:
    return base64.b64decode(value["content"], validate=True)


def validate_snapshot(value: dict | None, record: dict | None) -> None:
    if record is None:
        if value is not None:
            raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_INVALID")
    elif (
        value is None
        or value["mode"] not in {0o600, 0o644, 0o700, 0o755}
        or dependency.digest(content(value), record["text"]) != record["sha256"]
    ):
        raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_INVALID")


def prepare(root: Path, old: dict, new: dict) -> dict:
    installation = dependency.home(root)
    if dependency.verify(root, old):
        raise ValueError("INFRASTRUCTURE_UPGRADE_OLD_SOURCE_INCOMPLETE")
    before, after = inventory(old), inventory(new)
    # Neither a new file nor its future parent may adopt private local state.
    for name in after.keys() - before.keys():
        path = installation / name
        dependency.no_links(path)
        if path.exists() or any(p.exists() and not p.is_dir() for p in path.parents):
            raise ValueError("INFRASTRUCTURE_UPGRADE_NEW_PATH_OCCUPIED")
    files = dependency.unpack(dependency.download(new), new)
    materialized = {
        dependency.relative_path(new, name): {
            "content": base64.b64encode(data).decode("ascii"),
            "mode": mode,
        }
        for name, (data, mode) in files.items()
    }
    changes = {}
    for name in sorted(before.keys() | after.keys()):
        previous = snapshot(installation / name) if name in before else None
        following = materialized.get(name)
        if previous != following:
            changes[name] = {"before": previous, "after": following}
    return {
        "schema_version": 1,
        "state": "PREPARED",
        "installation": str(installation),
        "old_lock": old,
        "new_lock": new,
        "changes": changes,
    }


def validate_current(installation: Path, journal: dict, old: dict, new: dict) -> None:
    """Check the entire tree before the first write, including recovery mixtures."""
    before, after = inventory(old), inventory(new)
    changes = journal["changes"]
    names = before.keys() | after.keys()
    if not set(changes) <= names or journal["schema_version"] != 1:
        raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_INVALID")
    if journal["installation"] != str(installation):
        raise ValueError("INFRASTRUCTURE_UPGRADE_INSTALLATION_MISMATCH")
    for name in sorted(names):
        actual = snapshot(installation / name)
        change = changes.get(name)
        if change is not None:
            validate_snapshot(change["before"], before.get(name))
            validate_snapshot(change["after"], after.get(name))
            if actual not in (change["before"], change["after"]):
                raise ValueError(f"INFRASTRUCTURE_UPGRADE_SOURCE_CHANGED: {name}")
        elif (
            before.get(name) != after.get(name)
            or actual is None
            or (
                dependency.digest(content(actual), before[name]["text"])
                != before[name]["sha256"]
            )
        ):
            raise ValueError(f"INFRASTRUCTURE_UPGRADE_SOURCE_CHANGED: {name}")


def migrate(root: Path, previous_lock: Path, *, rollback: bool = False) -> Path:
    old = dependency.validate_lock(json.loads(previous_lock.read_text()))
    new = dependency.load(root)
    if dependency.identity(old) == dependency.identity(new):
        raise ValueError("INFRASTRUCTURE_UPGRADE_IDENTICAL_RELEASE")
    installation = dependency.home(root)
    marker = installation / "runtime/dependency.json"
    pointer = installation / "runtime/dependency-upgrade.json"
    name = old["archive_sha256"] + "-" + new["archive_sha256"] + ".json"
    journal_path = installation / "runtime/dependency-migrations" / name
    with dependency.operation(root):
        for path in (marker, pointer, journal_path):
            dependency.no_links(path)
        if not marker.is_file():
            raise ValueError("INFRASTRUCTURE_UPGRADE_OLD_IDENTITY_MISSING")
        actual_identity = json.loads(marker.read_text())
        if actual_identity not in (dependency.identity(old), dependency.identity(new)):
            raise ValueError("INFRASTRUCTURE_UPGRADE_IDENTITY_MISMATCH")
        if dependency.pending_upgrade(installation):
            if json.loads(pointer.read_text())["journal"] != name:
                raise ValueError("INFRASTRUCTURE_UPGRADE_OTHER_TRANSITION_PENDING")
        if journal_path.exists():
            journal = json.loads(journal_path.read_text())
            if journal["old_lock"] != old or journal["new_lock"] != new:
                raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_LOCK_MISMATCH")
        else:
            if rollback or actual_identity != dependency.identity(old):
                raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_MISSING")
            journal = prepare(root, old, new)
            write_json(journal_path, journal)
        validate_current(installation, journal, old, new)
        target = old if rollback else new
        terminal = "ROLLED_BACK" if rollback else "APPLIED"
        if journal["state"] == terminal and actual_identity == dependency.identity(
            target
        ):
            direction = "before" if rollback else "after"
            if any(
                snapshot(installation / relative) != change[direction]
                for relative, change in journal["changes"].items()
            ):
                raise ValueError("INFRASTRUCTURE_UPGRADE_SOURCE_CHANGED")
            if dependency.verify(root, target):
                raise ValueError("INFRASTRUCTURE_UPGRADE_INCOMPLETE")
            return installation
        if journal["state"] not in TERMINAL | {"PREPARED", "APPLYING", "ROLLING_BACK"}:
            raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_INVALID")
        journal["state"] = "ROLLING_BACK" if rollback else "APPLYING"
        # Write-ahead journal and pointer are durable before public files change.
        write_json(journal_path, journal)
        write_json(pointer, {"journal": name})
        direction = "before" if rollback else "after"
        for relative, change in journal["changes"].items():
            path = installation / relative
            desired = change[direction]
            actual = snapshot(path)
            if actual == desired:
                continue
            if actual not in (change["before"], change["after"]):
                raise ValueError("INFRASTRUCTURE_UPGRADE_SOURCE_CHANGED")
            if desired is None:
                path.unlink()
                sync_directory(path.parent)
            elif actual is not None and content(actual) == content(desired):
                update_public_mode(path, desired["mode"])
            else:
                atomic_write(path, content(desired), desired["mode"])
        if dependency.verify(root, target):
            raise ValueError("INFRASTRUCTURE_UPGRADE_INCOMPLETE")
        write_json(marker, dependency.identity(target))
        journal["state"] = terminal
        write_json(journal_path, journal)
    return installation
