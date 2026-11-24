"""Install one PMS Kafka identity locally, preserving issued certificate renewal."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import uuid
from pathlib import Path

FILES = ("ca.crt", "client.crt", "client.key")
MARKER = ".policy-management-kafka-identity.json"
UID = GID = 10001


def read_file(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("PMS_KAFKA_IDENTITY_REGULAR_FILE_REQUIRED")
        value = stream.read(65537)
    if not value or len(value) > 65536:
        raise ValueError("PMS_KAFKA_IDENTITY_FILE_INVALID")
    return value


def validate_pair(root: Path) -> None:
    try:
        context = ssl.create_default_context(cafile=str(root / "ca.crt"))
        context.load_cert_chain(
            str(root / "client.crt"), str(root / "client.key"), password=lambda: ""
        )
    except (OSError, ssl.SSLError, ValueError):
        raise ValueError("PMS_KAFKA_IDENTITY_TLS_INVALID") from None


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prepare(
    source: Path, target: Path, purpose: str, report_file: str = ""
) -> dict[str, str]:
    if purpose not in {"runtime", "admin"}:
        raise ValueError("PMS_KAFKA_IDENTITY_PURPOSE_INVALID")
    if report_file and (
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", report_file) is None
        or report_file in {*FILES, MARKER}
    ):
        raise ValueError("PMS_KAFKA_IDENTITY_REPORT_INVALID")
    if source.is_symlink() or target.is_symlink():
        raise ValueError("PMS_KAFKA_IDENTITY_DIRECTORY_REQUIRED")
    material = {name: read_file(source / name) for name in FILES}
    bindings = {
        name: hashlib.sha256(material[name]).hexdigest()
        for name in ("ca.crt", "client.key")
    }
    expected = {
        "schema_version": 1,
        "owner": "policy-management",
        "purpose": purpose,
        "bindings": bindings,
    }
    target.mkdir(parents=True, exist_ok=True)
    if list(target.iterdir()):
        present = {path.name for path in target.iterdir()}
        allowed = {
            *FILES,
            MARKER,
            *([report_file, "." + report_file + ".lock"] if report_file else []),
        }
        if not {*FILES, MARKER} <= present <= allowed:
            raise ValueError("PMS_KAFKA_IDENTITY_FOREIGN_OR_PARTIAL")
        for name in present - {*FILES, MARKER}:
            info = (target / name).lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
                != (UID, GID, 0o600)
            ):
                raise ValueError("PMS_KAFKA_IDENTITY_PERMISSIONS_CHANGED")
        if json.loads(read_file(target / MARKER)) != expected:
            raise ValueError("PMS_KAFKA_IDENTITY_BINDING_CHANGED")
        directory = target.stat()
        if (directory.st_uid, directory.st_gid, stat.S_IMODE(directory.st_mode)) != (
            UID,
            GID,
            0o700,
        ):
            raise ValueError("PMS_KAFKA_IDENTITY_PERMISSIONS_CHANGED")
        for name in (*FILES, MARKER):
            path = target / name
            value = read_file(path)
            info = path.stat()
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                UID,
                GID,
                0o600,
            ):
                raise ValueError("PMS_KAFKA_IDENTITY_PERMISSIONS_CHANGED")
            if name in bindings and value != material[name]:
                raise ValueError("PMS_KAFKA_IDENTITY_BINDING_CHANGED")
        validate_pair(target)
        return {"owner": "policy-management", "purpose": purpose, "state": "PRESERVED"}
    validate_pair(source)
    target.chmod(0o700)
    os.chown(target, UID, GID)
    for name, value in {
        **material,
        MARKER: json.dumps(expected, sort_keys=True).encode(),
    }.items():
        path = target / name
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(value)
            os.fchown(output.fileno(), UID, GID)
            os.fchmod(output.fileno(), 0o600)
            output.flush()
            os.fsync(output.fileno())
    sync_directory(target)
    return {"owner": "policy-management", "purpose": purpose, "state": "PREPARED"}


def ensure_volume(binding: Path, volume: str) -> str:
    """Create only this existing delivery binding's exact local named volume."""
    if (
        not binding.is_absolute()
        or any(p.is_symlink() for p in (binding, *binding.parents))
        or not binding.is_file()
        or binding.stat().st_size > 65536
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_BINDING_INVALID")
    spec = json.loads(binding.read_text())
    if (
        set(spec)
        != {
            "schema_version",
            "consumer_owner",
            "installation_id",
            "project",
            "docker",
            "docker_endpoint",
            "daemon_id",
            "image",
            "destinations",
            "report",
        }
        or type(spec["schema_version"]) is not int
        or spec["schema_version"] not in (1, 2)
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_BINDING_INVALID")
    if (
        re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", spec["project"]) is None
        or re.fullmatch(r"[a-z][a-z0-9-]{0,62}", spec["consumer_owner"]) is None
        or re.fullmatch(r"sha256:[a-f0-9]{64}", spec["image"]) is None
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_BINDING_INVALID")
    if (
        str(uuid.UUID(spec["daemon_id"])) != spec["daemon_id"]
        or (spec["schema_version"] == 2 and spec["installation_id"] != spec["project"])
        or (
            spec["schema_version"] == 1
            and str(uuid.UUID(spec["installation_id"])) != spec["installation_id"]
        )
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_BINDING_INVALID")
    report = spec["report"]["file"]
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", report) is None or report in {
        *FILES,
        MARKER,
    }:
        raise ValueError("PMS_KAFKA_IDENTITY_REPORT_INVALID")
    rows = [
        item
        for item in [*spec["destinations"], spec["report"]]
        if item["volume"] == volume
    ]
    if (
        not rows
        or len({item["role"] for item in rows}) != 1
        or spec["schema_version"] not in (1, 2)
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_VOLUME_INVALID")
    role = rows[0]["role"]
    if volume != spec["project"] + "_" + role or spec["report"]["volume"] != volume:
        raise ValueError("PMS_KAFKA_DELIVERY_VOLUME_INVALID")
    executable = Path(spec["docker"])
    if (
        not executable.is_absolute()
        or not executable.is_file()
        or not spec["docker_endpoint"].startswith("unix:///")
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_DOCKER_INVALID")

    def command(*args: str) -> str:
        return subprocess.run(
            [str(executable), "--host", spec["docker_endpoint"], *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    if command("info", "--format", "{{.ID}}") != spec["daemon_id"]:
        raise ValueError("PMS_KAFKA_DELIVERY_DAEMON_CHANGED")
    labels = {
        "io.aelev.owner": spec["consumer_owner"],
        "io.aelev.installation": spec["installation_id"],
        "io.aelev.role": role,
    }
    if spec["schema_version"] == 1:
        labels["io.aelev.project"] = spec["project"]
    if volume not in command("volume", "ls", "--format", "{{.Name}}").splitlines():
        arguments = [
            argument
            for key, value in labels.items()
            for argument in ("--label", key + "=" + value)
        ]
        command("volume", "create", *arguments, volume)
    info = json.loads(command("volume", "inspect", volume))
    if (
        len(info) != 1
        or info[0].get("Name") != volume
        or info[0].get("Driver") != "local"
        or info[0].get("Scope") != "local"
        or info[0].get("Options") not in (None, {})
        or info[0].get("Labels") != labels
    ):
        raise ValueError("PMS_KAFKA_DELIVERY_VOLUME_SCOPE_CHANGED")
    report = spec["report"]["file"]
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", report) is None or report in {
        *FILES,
        MARKER,
    }:
        raise ValueError("PMS_KAFKA_IDENTITY_REPORT_INVALID")
    return report


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ensure-volume", type=Path)
    parser.add_argument("--volume")
    args = parser.parse_args()
    if args.ensure_volume:
        if not args.volume:
            parser.error("--ensure-volume needs --volume")
        print(
            json.dumps(
                {
                    "owner": "policy-management",
                    "volume": args.volume,
                    "report_file": ensure_volume(args.ensure_volume, args.volume),
                }
            )
        )
    else:
        print(
            json.dumps(
                prepare(
                    Path("/run/secrets/kafka-source"),
                    Path("/run/secrets/kafka-identity"),
                    os.environ["AELEV_PMS_KAFKA_IDENTITY_PURPOSE"],
                    os.environ.get("AELEV_PMS_KAFKA_IDENTITY_REPORT_FILE", ""),
                )
            )
        )


if __name__ == "__main__":
    main()
