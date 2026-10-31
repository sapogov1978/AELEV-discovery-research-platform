"""Publish the owner's bounded client identity without exposing native files."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts


def client_mode(path: Path, config: dict[str, Any], *, directory: bool = False) -> None:
    if os.name != "nt":
        group = int(config["client_group"])
        if group not in {os.getgid(), *os.getgroups()} or group == 0:
            raise ValueError("CLIENT_GROUP_NOT_OWNED")
        os.chown(path, -1, group)
        path.chmod(0o750 if directory else 0o640)


def publish_status(config: dict[str, Any], status: dict[str, Any]) -> None:
    if not config.get("client_directory"):
        return
    root = Path(config["client_directory"])
    marker = root / "owner.json"
    if (
        root.is_symlink()
        or marker.is_symlink()
        or json.loads(marker.read_text()).get("owner") != "advance-screening"
    ):
        raise ValueError("CLIENT_DIRECTORY_OWNER_INVALID")
    path = root / "status.json"
    artifacts.save(path, status)
    client_mode(path, config)


def prepare(config: dict[str, Any], native_root: Path) -> None:
    """Export only the same owner's key and technical metadata to a mount."""
    root = artifacts.owner_root(Path(config["client_directory"]))
    if root == native_root.resolve() or root in native_root.resolve().parents:
        raise ValueError("CLIENT_DIRECTORY_IS_NATIVE_INSTALL")
    key = root / "api.key"
    raw = Path(config["api_key"]).read_bytes()
    if key.is_symlink() or (key.exists() and key.read_bytes() != raw):
        raise ValueError("CLIENT_KEY_ALREADY_DIFFERENT")
    if not key.exists():
        descriptor = os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    client_mode(key, config)
    for name, value in (
        ("connection.json", json.loads((native_root / "connection.json").read_text())),
        (
            "config.json",
            {key: config[key] for key in ("owner", "model_digest", "binary_digest")},
        ),
    ):
        path = root / name
        artifacts.save(path, value)
        client_mode(path, config)
    if (native_root / "status.json").is_file():
        publish_status(config, json.loads((native_root / "status.json").read_text()))
    client_mode(root, config, directory=True)
