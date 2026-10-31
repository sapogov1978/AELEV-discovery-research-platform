"""Prepare native configuration offline and apply only with no live runtime."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False
    ).encode()


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def object_value(value: Any) -> dict[str, Any]:
    require(type(value) is dict, "ASC_NATIVE_CONFIGURATION_INVALID")
    return cast(dict[str, Any], value)


def synchronize(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def current(root: Path) -> bytes | None:
    path = root / "config.json"
    return artifacts.read_private(path) if path.exists() or path.is_symlink() else None


def snapshot(path: Path) -> tuple[int, ...]:
    require(
        path.is_absolute()
        and path.resolve(strict=True) == path
        and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)),
        "ASC_NATIVE_RELEASE_SOURCE_UNSAFE",
    )
    info = path.stat(follow_symlinks=False)
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and (
            os.name == "nt" or info.st_uid == os.getuid() and not info.st_mode & 0o022
        ),
        "ASC_NATIVE_RELEASE_SOURCE_UNSAFE",
    )
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def dependency(path: Path, expected: str) -> None:
    require(
        re.fullmatch(r"[a-f0-9]{64}", expected) is not None,
        "ASC_NATIVE_RELEASE_IDENTITY_INVALID",
    )
    before = snapshot(path)
    require(
        artifacts.digest(path) == expected and snapshot(path) == before,
        "ASC_NATIVE_RELEASE_SOURCE_CHANGED",
    )


def key(root: Path, config: dict[str, Any]) -> str:
    require(
        config.get("api_key") == str(root / "api.key"), "ASC_NATIVE_KEY_SCOPE_CHANGED"
    )
    return sha(artifacts.read_private(root / "api.key", 4096))


def validate(
    root: Path, value: dict[str, Any], verify_package: Callable[[Path], str]
) -> None:
    require(
        value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("host", {}).get("system") in {"Darwin", "Linux", "Windows"}
        and isinstance(value.get("binary"), str)
        and Path(value["binary"]).is_relative_to(root / "releases"),
        "ASC_NATIVE_CONFIGURATION_INVALID",
    )
    dependency(Path(value["binary"]), value["binary_digest"])
    bundle = Path(value["bundle"])
    require(
        bundle.is_absolute()
        and bundle.is_relative_to(root / "bundles")
        and bundle.resolve(strict=True) == bundle
        and not any(
            p.is_symlink() or p.is_junction() for p in (bundle, *bundle.parents)
        )
        and verify_package(bundle) == bundle.name,
        "ASC_NATIVE_PACKAGE_IDENTITY_CHANGED",
    )
    model = object_value(value["model_identity"])
    require(
        value["model_digest"] == model["sha256"]
        and Path(value["model"]).name == model["file"]
        and type(model["bytes"]) is int
        and Path(value["model"]).stat().st_size == model["bytes"],
        "ASC_NATIVE_MODEL_IDENTITY_CHANGED",
    )
    dependency(Path(value["model"]), value["model_digest"])
    if value.get("adapter"):
        path = Path(value["adapter"])
        require(
            path.is_absolute()
            and path.is_relative_to(root.parent / "training-runtime/exports"),
            "ASC_NATIVE_ADAPTER_SCOPE_CHANGED",
        )
        dependency(path, value["adapter_digest"])
    key(root, value)


def replace(path: Path, before: bytes | None, after: bytes) -> None:
    actual = (
        artifacts.read_private(path) if path.exists() or path.is_symlink() else None
    )
    require(actual == before, "ASC_NATIVE_CONFIGURATION_CHANGED")
    descriptor, temporary = tempfile.mkstemp(
        prefix=".asc-native-config-", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        artifacts.private(Path(temporary))
        actual = (
            artifacts.read_private(path) if path.exists() or path.is_symlink() else None
        )
        require(actual == before, "ASC_NATIVE_CONFIGURATION_CHANGED")
        os.replace(temporary, path)
        synchronize(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def immutable(path: Path, raw: bytes) -> None:
    if path.exists() or path.is_symlink():
        require(
            artifacts.read_private(path) == raw,
            "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
        )
    else:
        replace(path, None, raw)


def load(operation: Path, root: Path) -> tuple[dict[str, Any], bytes | None, bytes]:
    artifacts.check_private(operation, directory=True)
    raw = artifacts.read_private(operation / "intent.json")
    value = object_value(json.loads(raw))
    require(
        operation.parent == root / "installation-generations"
        and operation.name == sha(raw)
        and set(value)
        in (
            {"owner", "schema_version", "root", "source", "target", "previous", "key"},
            {
                "owner",
                "schema_version",
                "root",
                "source",
                "target",
                "previous",
                "key",
                "native",
            },
        )
        and value["owner"] == "advance-screening"
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["root"] == str(root),
        "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
    )
    source = (
        base64.b64decode(value["source"], validate=True)
        if value["source"] is not None
        else None
    )
    target = base64.b64decode(value["target"], validate=True)
    require(
        artifacts.read_private(operation / "target.json") == target,
        "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
    )
    candidate = object_value(json.loads(target))
    if "native" in value:
        connection = object_value(value["native"])
        require(
            set(connection) == {"source", "target"}
            and candidate.get("native_compute") is True,
            "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
        )
        raw_connection = base64.b64decode(connection["target"], validate=True)
        require(
            artifacts.read_private(operation / "native-invitation.json")
            == raw_connection,
            "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
        )
        object_value(json.loads(raw_connection))
        if connection["source"] is not None:
            object_value(
                json.loads(base64.b64decode(connection["source"], validate=True))
            )
    require(sha(raw) == operation.name, "ASC_NATIVE_INSTALLATION_RECORD_CHANGED")
    return value, source, target


def selected(root: Path) -> Path | None:
    path = root / "installation-generations/current.json"
    if not path.exists() and not path.is_symlink():
        return None
    value = object_value(json.loads(artifacts.read_private(path)))
    require(
        set(value) == {"generation"}
        and re.fullmatch(r"[a-f0-9]{64}", value["generation"]) is not None,
        "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
    )
    operation = path.parent / value["generation"]
    load(operation, root)
    return operation


def phase(operation: Path) -> str:
    state = object_value(json.loads(artifacts.read_private(operation / "state.json")))
    require(
        set(state) == {"generation", "phase"}
        and state["generation"] == operation.name
        and state["phase"]
        in {"PREPARED", "CONNECTION_INTENT", "CONFIG_INTENT", "CONFIGURED", "EXPORTED"},
        "ASC_NATIVE_INSTALLATION_RECORD_CHANGED",
    )
    return str(state["phase"])


def advance(operation: Path, name: str) -> None:
    artifacts.save(
        operation / "state.json", {"generation": operation.name, "phase": name}
    )
    synchronize(operation)


def prepare(
    root: Path,
    candidate: dict[str, Any],
    *,
    source: bytes | None,
    verify_package: Callable[[Path], str],
    native: bytes | None = None,
) -> Path:
    artifacts.owner_root(root, read_only=True)
    require(current(root) == source, "ASC_NATIVE_CONFIGURATION_CHANGED")
    validate(root, candidate, verify_package)
    target = encoded(candidate)
    native_before = read_native(root)
    if candidate.get("native_compute"):
        if native is None:
            native = native_before
        require(native is not None, "ASC_NATIVE_INVITATION_REQUIRED")
        assert native is not None
        validate_native(root, candidate, native)
        if native_before is not None:
            require(
                json.loads(native_before) == json.loads(native),
                "ASC_NATIVE_EXISTING_SCOPE_CHANGED",
            )
            native = native_before
    else:
        require(native is None, "ASC_NATIVE_INVITATION_SCOPE_MISMATCH")
    previous_operation = selected(root)
    if previous_operation is not None:
        record, old_source, old_target = load(previous_operation, root)
        previous_phase = phase(previous_operation)
        recorded_native = record.get("native", {}).get("target")
        expected_native = (
            base64.b64encode(native).decode() if native is not None else None
        )
        if (
            old_target == target
            and current(root) in (old_source, target)
            and recorded_native == expected_native
        ):
            require(record["key"] == key(root, candidate), "ASC_NATIVE_KEY_CHANGED")
            return previous_operation
        require(
            previous_phase == "EXPORTED", "ASC_NATIVE_INSTALLATION_PENDING_PRESERVED"
        )
    directory = root / "installation-generations"
    if not directory.exists():
        directory.mkdir(mode=0o700)
    artifacts.check_private(directory, directory=True)
    previous = root / "previous-config.json"
    prior = (
        artifacts.read_private(previous)
        if previous.exists() or previous.is_symlink()
        else None
    )
    record: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "root": str(root),
        "source": base64.b64encode(source).decode() if source is not None else None,
        "target": base64.b64encode(target).decode(),
        "previous": base64.b64encode(prior).decode() if prior is not None else None,
        "key": key(root, candidate),
    }
    if native is not None:
        record["native"] = {
            "source": (
                base64.b64encode(native_before).decode()
                if native_before is not None
                else None
            ),
            "target": base64.b64encode(native).decode(),
        }
    raw = encoded(record)
    operation = directory / sha(raw)
    if not operation.exists():
        operation.mkdir(mode=0o700)
    artifacts.check_private(operation, directory=True)
    immutable(operation / "target.json", target)
    if native is not None:
        immutable(operation / "native-invitation.json", native)
    immutable(operation / "intent.json", raw)
    if not (operation / "state.json").exists():
        advance(operation, "PREPARED")
    phase(operation)
    synchronize(operation)
    synchronize(directory)
    require(current(root) == source, "ASC_NATIVE_CONFIGURATION_CHANGED")
    require(read_native(root) == native_before, "ASC_NATIVE_EXISTING_SCOPE_CHANGED")
    artifacts.save(directory / "current.json", {"generation": operation.name})
    synchronize(directory)
    synchronize(root)
    return operation


def read_native(root: Path) -> bytes | None:
    path = root / "native-compute.json"
    return (
        artifacts.read_private(path, 65536)
        if path.exists() or path.is_symlink()
        else None
    )


def validate_native(root: Path, candidate: dict[str, Any], raw: bytes) -> None:
    """Only validate the fixed invitation; never bind or read remote state."""
    import uuid

    from asc_host_native_bridge import Client

    require(len(raw) <= 65536, "ASC_NATIVE_INVITATION_PRIVATE_REQUIRED")
    manifest = object_value(
        json.loads((Path(candidate["bundle"]) / "package.json").read_bytes())
    )
    require(
        "asc_host_native_bridge.py" in manifest["files"],
        "ASC_NATIVE_HOST_PACKAGE_REQUIRED",
    )
    Client(root, candidate, str(uuid.uuid4()), invitation=object_value(json.loads(raw)))


def apply(
    root: Path,
    operation: Path,
    *,
    require_stopped: Callable[[], None],
    require_idle: Callable[[], None],
    exports: Callable[[dict[str, Any]], None],
    verify_package: Callable[[Path], str],
) -> dict[str, Any]:
    require(selected(root) == operation, "ASC_NATIVE_INSTALLATION_SELECTION_CHANGED")
    record, source, target = load(operation, root)
    candidate = object_value(json.loads(target))
    require(key(root, candidate) == record["key"], "ASC_NATIVE_KEY_CHANGED")
    actual = current(root)
    require(actual in (source, target), "ASC_NATIVE_CONFIGURATION_CHANGED")
    name = phase(operation)
    native_source = native_target = None
    if "native" in record:
        native_record = object_value(record["native"])
        native_source = (
            base64.b64decode(native_record["source"], validate=True)
            if native_record["source"] is not None
            else None
        )
        native_target = base64.b64decode(native_record["target"], validate=True)
        validate_native(root, candidate, native_target)
        require(
            read_native(root) in (native_source, native_target),
            "ASC_NATIVE_EXISTING_SCOPE_CHANGED",
        )
        if name in {"CONFIG_INTENT", "CONFIGURED", "EXPORTED"}:
            require(
                read_native(root) == native_target, "ASC_NATIVE_EXISTING_SCOPE_CHANGED"
            )
    if name == "EXPORTED":
        require(actual == target, "ASC_NATIVE_CONFIGURATION_CHANGED")
        validate(root, candidate, verify_package)
        return candidate
    # No application config or export is written until the real native runtime
    # lease is free and its scheduler cannot start another predecessor.
    try:
        with artifacts.instance_lock(root, "runtime.lock"):
            require_stopped()
            require_idle()
            validate(root, candidate, verify_package)
            if name == "PREPARED":
                advance(
                    operation,
                    (
                        "CONNECTION_INTENT"
                        if native_target is not None
                        else "CONFIG_INTENT"
                    ),
                )
                name = phase(operation)
            if name == "CONNECTION_INTENT":
                require(
                    native_target is not None, "ASC_NATIVE_INSTALLATION_RECORD_CHANGED"
                )
                assert native_target is not None
                require_idle()
                if read_native(root) != native_target:
                    replace(root / "native-compute.json", native_source, native_target)
                advance(operation, "CONFIG_INTENT")
                name = "CONFIG_INTENT"
            if name == "CONFIG_INTENT":
                if source is not None:
                    previous = root / "previous-config.json"
                    original = (
                        base64.b64decode(record["previous"], validate=True)
                        if record["previous"] is not None
                        else None
                    )
                    content = (
                        artifacts.read_private(previous)
                        if previous.exists() or previous.is_symlink()
                        else None
                    )
                    require(
                        content in (original, source),
                        "ASC_NATIVE_PREVIOUS_CONFIGURATION_CHANGED",
                    )
                    if content != source:
                        replace(previous, original, source)
                require_idle()
                if current(root) != target:
                    replace(root / "config.json", source, target)
                advance(operation, "CONFIGURED")
            require(current(root) == target, "ASC_NATIVE_CONFIGURATION_CHANGED")
            exports(candidate)
            advance(operation, "EXPORTED")
    except BlockingIOError:
        raise ValueError("ASC_NATIVE_RUNTIME_UPDATE_REQUIRES_QUIESCENCE") from None
    return candidate
