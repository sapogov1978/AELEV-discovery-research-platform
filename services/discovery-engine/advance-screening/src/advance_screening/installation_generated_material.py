"""Preserve old generated observation bytes before replacing unused staging."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any, cast

from .installation_docker import Docker
from .installation_files import atomic
from .installation_material import FILES, LIMIT, existing
from .json_codec import encode

ROLE = "observation-configuration"
TARGET = "/var/lib/aelev-material"
HELPER = "advance_screening.installation_material"
INVALID = "ASC_INSTALL_GENERATED_STAGING_INVALID"


def document(value: Any, installation: str, *, empty: bool) -> dict[str, Any]:
    """Validate the one public bundle and its bounded original bytes."""
    if not isinstance(value, dict):
        raise ValueError(INVALID)
    result = cast(dict[str, Any], value)
    if (
        set(result) != {"owner", "schema_version", "installation_id", "role", "files"}
        or result.get("owner") != "advance-screening"
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result.get("installation_id") != installation
        or result.get("role") != ROLE
        or not isinstance(result.get("files"), dict)
    ):
        raise ValueError(INVALID)
    files = cast(dict[str, Any], result["files"])
    if set(files) != FILES[ROLE] and not (empty and not files):
        raise ValueError(INVALID)
    for raw in files.values():
        if not isinstance(raw, str) or len(raw) > LIMIT:
            raise ValueError(INVALID)
        decoded = base64.b64decode(raw, validate=True)
        if not 0 < len(decoded) <= 256 * 1024:
            raise ValueError(INVALID)
    if len(encode(result)) > LIMIT:
        raise ValueError(INVALID)
    return result


def stage(docker: Docker, root: Path, helper_image: str, payload: bytes) -> bytes:
    """One existing operator lock encloses archive, exact seed and verification."""
    if len(payload) > LIMIT:
        raise ValueError(INVALID)
    document(json.loads(payload), docker.installation_id, empty=False)
    name = docker.resource_name(ROLE)
    original = docker.require_owned("volume", name, ROLE)
    if (
        original.get("Driver") != "local"
        or original.get("Scope") != "local"
        or original.get("Options") not in (None, {})
    ):
        raise ValueError(INVALID)

    def unused() -> None:
        if docker.require_owned(
            "volume", name, ROLE
        ) != original or docker.volume_consumers(name):
            raise ValueError("ASC_INSTALL_GENERATED_STAGING_IN_USE")

    unused()
    archive = root / "generated-originals" / ROLE
    if any(path.is_symlink() for path in (archive, *archive.parents)):
        raise ValueError(INVALID)
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = archive.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError(INVALID)
    previous, binding = archive / "previous.json", archive / "binding.json"
    if any(
        path.name not in {previous.name, binding.name} for path in archive.iterdir()
    ):
        raise ValueError(INVALID)
    expected = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "role": ROLE,
        "target_sha256": hashlib.sha256(payload).hexdigest(),
    }
    if binding.exists() or binding.is_symlink():
        saved = json.loads(existing(binding, 0o600))
        raw = existing(previous, 0o600, limit=LIMIT)
        if (
            not isinstance(saved, dict)
            or type(cast(dict[str, Any], saved).get("schema_version")) is not int
            or saved != {**expected, "previous_sha256": hashlib.sha256(raw).hexdigest()}
        ):
            raise ValueError(INVALID)
        document(json.loads(raw), docker.installation_id, empty=True)
    else:
        raw = docker.task(
            image_id=helper_image,
            module=HELPER,
            arguments=(
                "snapshot-observation",
                "--root",
                TARGET,
                "--installation-id",
                docker.installation_id,
            ),
            volumes=((name, ROLE, TARGET, True),),
        )
        if len(raw) > LIMIT:
            raise ValueError(INVALID)
        raw = encode(document(json.loads(raw), docker.installation_id, empty=True))
        if previous.exists() or previous.is_symlink():
            if existing(previous, 0o600, limit=LIMIT) != raw:
                raise ValueError(INVALID)
        else:
            atomic(previous, raw)
        unused()
        atomic(
            binding,
            encode({**expected, "previous_sha256": hashlib.sha256(raw).hexdigest()}),
        )
    unused()
    result = docker.task(
        image_id=helper_image,
        module=HELPER,
        arguments=("seed", "--root", TARGET, "--replace"),
        payload=payload,
        volumes=((name, ROLE, TARGET, False),),
    )
    unused()
    return result
