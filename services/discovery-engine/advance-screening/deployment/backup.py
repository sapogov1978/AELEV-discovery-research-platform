"""Dump only the owner's database with its own mTLS identity and pinned client."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

OWNER = "advance-screening"
SERVICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE / "src"))

from advance_screening.database_backup_connection import (  # noqa: E402
    CLIENT,
    connection,
)


def owned_symlink(path: Path) -> bool:
    boundary = SERVICE.absolute()
    absolute = path.absolute()
    return any(
        parent.is_symlink()
        for parent in (absolute, *absolute.parents)
        if parent == boundary or boundary in parent.parents
    )


def dump(secrets: Path, destination: Path, network: str) -> dict[str, object]:
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+", network)
        or owned_symlink(secrets)
        or not secrets.is_dir()
        or destination.exists()
        or owned_symlink(destination)
        or not destination.resolve().is_relative_to(
            (SERVICE / "models/database-backups").resolve()
        )
        or secrets.resolve() != (SERVICE / "secrets/database").resolve()
    ):
        raise ValueError("ASC_BACKUP_TARGET_INVALID")
    sys.path.insert(0, str(SERVICE / "host-runtime"))
    from asc_host_artifacts import child_environment
    from asc_host_install import docker_context

    context = docker_context()
    environment, pgpass = connection(secrets)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.parent.chmod(0o700)
    with tempfile.TemporaryDirectory(
        prefix=".asc-pgpass-", dir=destination.parent
    ) as temporary:
        password = Path(temporary) / "pgpass"
        with password.open("x") as stream:
            password.chmod(0o600)
            stream.write(pgpass)
            stream.flush()
            os.fsync(stream.fileno())
        arguments = [
            "docker",
            "--context",
            context,
            "run",
            "--rm",
            "--network",
            network,
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--memory",
            "256m",
            "--cpus",
            "0.5",
            "--mount",
            f"type=bind,source={secrets.resolve()},target=/run/secrets/database,readonly",
            "--mount",
            f"type=bind,source={temporary},target=/run/backup-password,readonly",
            "--mount",
            f"type=bind,source={destination.parent.resolve()},target=/backup",
        ]
        for name in environment:
            arguments += ["--env", name]
        arguments += [
            CLIENT,
            "pg_dump",
            "--no-password",
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "--file",
            "/backup/" + destination.name,
        ]
        subprocess.run(
            arguments,
            env={**child_environment(), **environment},
            check=True,
            timeout=600,
        )
    destination.chmod(0o600)
    with destination.open("rb") as stream:
        os.fsync(stream.fileno())
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    report: dict[str, object] = {
        "owner": OWNER,
        "file": destination.name,
        "bytes": destination.stat().st_size,
        "sha256": sha,
        "client": CLIENT,
    }
    manifest = destination.with_suffix(destination.suffix + ".json")
    with manifest.open("x") as stream:
        json.dump(report, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    manifest.chmod(0o600)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--secrets", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--network", required=True)
    args = parser.parse_args()
    print(
        json.dumps(dump(args.secrets, args.destination, args.network), sort_keys=True)
    )
