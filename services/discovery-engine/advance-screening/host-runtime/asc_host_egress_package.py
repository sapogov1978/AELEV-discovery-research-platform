"""Acquire a pinned public renewal interface without mounting provider state."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tarfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_egress import object_value, read
from asc_host_recovery import RecoveryOperator, publish, require

MODULES = ("renewal.py", "provision.py", "authorization.py")
FILES = {*MODULES, "renewal.sha256"}


def synchronize(directory: Path) -> None:
    """Commit own directory entries before publishing a dependent receipt."""
    require(os.name != "nt", "ASC_INSTALL_EGRESS_LEGACY_TASK_OS_UNSUPPORTED")
    artifacts.check_private(directory, directory=True)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def entries(directory: Path, files: dict[str, bytes], *, complete: bool) -> None:
    """Retain only verified interrupted prefixes; never admit importable extras."""
    counts = {name: 0 for name in files}
    for path in directory.iterdir():
        if path.name in files:
            continue
        matched = False
        for name, data in files.items():
            pending = path.name == name + ".pending" and not complete
            prefix = name + ".partial-"
            partial = (
                path.name.startswith(prefix)
                and re.fullmatch(r"[a-f0-9]{64}", path.name[len(prefix) :]) is not None
            )
            if pending or partial:
                raw = read(path, 65536)
                require(data.startswith(raw), "ASC_INSTALL_EGRESS_PACKAGE_CHANGED")
                if partial:
                    counts[name] += 1
                    require(
                        hashlib.sha256(raw).hexdigest() == path.name[len(prefix) :]
                        and counts[name] <= 3,
                        "ASC_INSTALL_EGRESS_PACKAGE_CHANGED",
                    )
                matched = True
                break
        require(matched, "ASC_INSTALL_EGRESS_PACKAGE_CHANGED")


def unpack(raw: bytes) -> dict[str, bytes]:
    """Read four regular files only; never extract archive paths."""
    require(0 < len(raw) <= 262144, "ASC_INSTALL_EGRESS_PACKAGE_INVALID")
    result: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for index, item in enumerate(archive):
                path = PurePosixPath(item.name)
                require(index < 8, "ASC_INSTALL_EGRESS_PACKAGE_INVALID")
                if item.isdir() and str(path) == ".":
                    continue
                require(
                    not path.is_absolute()
                    and ".." not in path.parts
                    and str(path) in FILES
                    and str(path) not in result
                    and item.isreg()
                    and not item.mode & 0o022
                    and 0 < item.size <= 65536,
                    "ASC_INSTALL_EGRESS_PACKAGE_INVALID",
                )
                body = archive.extractfile(item)
                require(body is not None, "ASC_INSTALL_EGRESS_PACKAGE_INVALID")
                assert body is not None
                data = body.read(item.size + 1)
                require(len(data) == item.size, "ASC_INSTALL_EGRESS_PACKAGE_INVALID")
                result[str(path)] = data
    except (tarfile.TarError, OSError):
        raise ValueError("ASC_INSTALL_EGRESS_PACKAGE_INVALID") from None
    require(set(result) == FILES, "ASC_INSTALL_EGRESS_PACKAGE_INVALID")
    verify(result)
    return result


def verify(files: dict[str, bytes]) -> dict[str, str]:
    """Verify the provider's closed manifest, not an owner-defined code copy."""
    try:
        rows = files["renewal.sha256"].decode("ascii").splitlines()
        require(len(rows) == 3, "ASC_INSTALL_EGRESS_PACKAGE_DIGEST_INVALID")
        expected: dict[str, str] = {}
        for row in rows:
            parts = row.split("  ")
            require(
                len(parts) == 2
                and parts[1] in MODULES
                and parts[1] not in expected
                and re.fullmatch(r"[a-f0-9]{64}", parts[0]) is not None,
                "ASC_INSTALL_EGRESS_PACKAGE_DIGEST_INVALID",
            )
            expected[parts[1]] = parts[0]
        actual = {name: hashlib.sha256(files[name]).hexdigest() for name in MODULES}
        require(actual == expected, "ASC_INSTALL_EGRESS_PACKAGE_DIGEST_INVALID")
        return actual
    except (KeyError, UnicodeError):
        raise ValueError("ASC_INSTALL_EGRESS_PACKAGE_DIGEST_INVALID") from None


def location(
    client: RecoveryOperator, installation: str, identifier: str
) -> tuple[Path, dict[str, Any]]:
    require(
        re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is not None
        and str(uuid.UUID(installation)) == installation
        and uuid.UUID(installation).int != 0,
        "ASC_INSTALL_EGRESS_PINNED_IMAGE_REQUIRED",
    )
    binding = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "project": client.project,
        "daemon_id": client.daemon,
        "image_id": identifier,
    }
    suffix = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return client.cache / ("egress-provider-" + suffix), binding


def cached(
    client: RecoveryOperator, installation: str, identifier: str
) -> tuple[Path, dict[str, str]]:
    """Verify an acquired public reader offline; maintenance must not need Docker."""
    artifacts.owner_root(client.cache, read_only=True)
    directory, binding = location(client, installation, identifier)
    artifacts.check_private(directory, directory=True)
    receipt_raw = read(directory / "release.json", 8192)
    selected = object_value(json.loads(receipt_raw))
    require(
        set(selected) == {*binding, "files"}
        and type(selected.get("schema_version")) is int
        and {key: selected.get(key) for key in binding} == binding
        and isinstance(selected.get("files"), dict)
        and set(selected["files"]) == FILES,
        "ASC_INSTALL_EGRESS_PACKAGE_CHANGED",
    )
    content = {name: read(directory / name, 65536) for name in FILES}
    entries(directory, {**content, "release.json": receipt_raw}, complete=True)
    require(
        {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        == selected["files"],
        "ASC_INSTALL_EGRESS_PACKAGE_CHANGED",
    )
    return directory, verify(content)


def acquire(
    client: RecoveryOperator, installation: str, reference: str
) -> tuple[str, Path, dict[str, str]]:
    """Retain one cold packaging shell; never execute the provider on acquisition."""
    require(
        re.fullmatch(
            r"(?:[A-Za-z0-9][A-Za-z0-9._:/-]*@)?sha256:[a-f0-9]{64}", reference
        )
        is not None
        and str(uuid.UUID(installation)) == installation
        and uuid.UUID(installation).int != 0,
        "ASC_INSTALL_EGRESS_PINNED_IMAGE_REQUIRED",
    )
    require(
        client.command("info", "--format", "{{.ID}}").decode().strip() == client.daemon,
        "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
    )
    try:
        raw = client.command("image", "inspect", reference, "--format", "{{json .}}")
    except ValueError as error:
        if str(error) != "ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND" or "@" not in reference:
            raise
        client.command("pull", reference)
        raw = client.command("image", "inspect", reference, "--format", "{{json .}}")
    image = json.loads(raw)
    identifier = image.get("Id")
    require(
        isinstance(identifier, str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is not None
        and ("@" in reference or identifier == reference)
        and not image.get("Config", {}).get("Volumes")
        and image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.egress.renewal-interface")
        == "1",
        "ASC_INSTALL_EGRESS_PACKAGE_PROTOCOL_MISMATCH",
    )
    assert isinstance(identifier, str)
    root = artifacts.owner_root(
        client.cache, read_only=(client.cache / "owner.json").exists()
    )
    synchronize(root)
    directory, binding = location(client, installation, identifier)
    suffix = directory.name.removeprefix("egress-provider-")
    if not directory.exists():
        directory.mkdir(mode=0o700)
        artifacts.private(directory, directory=True)
    artifacts.check_private(directory, directory=True)
    with artifacts.instance_lock(root, "egress-acquisition.lock"):
        receipt = directory / "release.json"
        if receipt.exists() or receipt.is_symlink():
            selected_directory, modules = cached(client, installation, identifier)
            return identifier, selected_directory, modules
        name = "asc-egress-package-" + suffix[:24]
        found = (
            client.command(
                "ps",
                "--all",
                "--no-trunc",
                "--filter",
                "name=^/" + name + "$",
                "--format",
                "{{.ID}}",
            )
            .decode()
            .splitlines()
        )
        require(len(found) <= 1, "ASC_INSTALL_EGRESS_PACKAGE_AMBIGUOUS")
        labels = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.project": client.project,
            "io.aelev.installation": installation,
            "io.aelev.role": "egress-operator-package",
        }
        if not found:
            arguments = [
                "create",
                "--name",
                name,
                "--read-only",
                "--network",
                "none",
                "--no-healthcheck",
            ]
            for key, value in sorted(labels.items()):
                arguments += ["--label", key + "=" + value]
            client.command(*arguments, identifier)
        shell = cast(
            dict[str, Any],
            json.loads(
                client.command("container", "inspect", name, "--format", "{{json .}}")
            ),
        )
        require(
            shell.get("Image") == identifier
            and shell.get("Name") == "/" + name
            and shell.get("Config", {}).get("Labels")
            == {**image.get("Config", {}).get("Labels", {}), **labels}
            and shell.get("State", {}).get("Status") == "created"
            and shell.get("HostConfig", {}).get("ReadonlyRootfs") is True
            and shell.get("HostConfig", {}).get("NetworkMode") == "none"
            and not shell.get("Mounts")
            and re.fullmatch(r"[a-f0-9]{64}", shell.get("Id", "")) is not None,
            "ASC_INSTALL_EGRESS_PACKAGE_SHELL_CHANGED",
        )
        content = unpack(
            client.command("cp", shell["Id"] + ":/opt/aelev-egress/.", "-")
        )
        receipt_raw = json.dumps(
            {
                **binding,
                "files": {
                    key: hashlib.sha256(data).hexdigest()
                    for key, data in content.items()
                },
            },
            sort_keys=True,
        ).encode()
        entries(directory, {**content, "release.json": receipt_raw}, complete=False)
        for filename, data in content.items():
            publish(directory / filename, data)
        synchronize(directory)
        synchronize(root)
        publish(receipt, receipt_raw)
        synchronize(directory)
        return identifier, directory, verify(content)
