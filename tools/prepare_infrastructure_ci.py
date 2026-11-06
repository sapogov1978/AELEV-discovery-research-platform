#!/usr/bin/env python3
"""Restore the pinned release using a repository-specific read-only deploy key."""

from __future__ import annotations

import io
import os
import shlex
import stat
import subprocess
import tempfile
import tarfile
import zipfile
from pathlib import Path

import infrastructure_dependency as dependency

# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
HOST_KEY = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n"


def source_archive(root: Path, directory: Path, key: str) -> Path:
    lock = dependency.load(root)
    private = directory / "read-key"
    private.write_bytes((key.replace("\r\n", "\n").strip() + "\n").encode("utf-8"))
    private.chmod(0o600)
    if os.name == "nt":
        account = subprocess.check_output(["whoami"], text=True).strip()
        subprocess.run(
            ["icacls", str(private), "/inheritance:r", "/grant:r", f"{account}:(R)"],
            capture_output=True,
            check=True,
        )
    known = directory / "known_hosts"
    known.write_text(HOST_KEY, encoding="utf-8")
    environment = os.environ.copy()
    environment.pop("INFRASTRUCTURE_DEPLOY_KEY", None)
    environment["GIT_SSH_COMMAND"] = shlex.join(
        [
            "ssh",
            "-i",
            private.as_posix(),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UserKnownHostsFile=" + known.as_posix(),
        ]
    )
    source = directory / "source.git"
    subprocess.run(
        ["git", "init", "--bare", str(source)], check=True, capture_output=True
    )
    fetched = subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "fetch",
            "--depth=1",
            "git@github.com:" + dependency.REPOSITORY + ".git",
            lock["source_commit"],
        ],
        env=environment,
        check=False,
        capture_output=True,
    )
    if fetched.returncode:
        message = fetched.stderr.lower()
        reason = "transport"
        if b"libcrypto" in message or b"invalid format" in message:
            reason = "key-format"
        elif b"host key verification failed" in message:
            reason = "host-key"
        elif b"permission denied" in message or b"repository not found" in message:
            reason = "read-access"
        raise ValueError("INFRASTRUCTURE_FETCH_FAILED: " + reason)
    raw = subprocess.check_output(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-C",
            str(source),
            "archive",
            lock["source_commit"],
            *(
                [dependency.PREFIX.rstrip("/")]
                if lock.get("schema_version", 1) == 1
                else []
            ),
        ]
    )
    records = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive:
            if member.name.split("/", 1)[0] in lock.get("excluded_roots", []):
                continue
            if member.isdir():
                continue
            if (
                not member.isfile()
                or member.name not in lock["files"]
                or member.name in records
            ):
                raise ValueError("INFRASTRUCTURE_GIT_MEMBER_INVALID")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("INFRASTRUCTURE_GIT_CONTENT_MISSING")
            records[member.name] = (stream.read(), member.mode)
    output = directory / "infrastructure.zip"
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as archive:
        for name, (data, mode) in sorted(records.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (
                stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)
            ) << 16
            archive.writestr(info, data)
    dependency.unpack(output.read_bytes(), lock)
    if dependency.digest(output.read_bytes()) != lock["archive_sha256"]:
        raise ValueError("INFRASTRUCTURE_GIT_RELEASE_DIGEST_MISMATCH")
    return output


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    key = os.environ.pop("INFRASTRUCTURE_DEPLOY_KEY", "")
    if not key:
        raise SystemExit(
            "INFRASTRUCTURE_DEPLOY_KEY is required for this private dependency"
        )
    with tempfile.TemporaryDirectory(prefix="infrastructure-ci-") as temporary:
        directory = Path(temporary)
        archive = source_archive(root, directory, key)
        os.environ["DRP_INFRASTRUCTURE_ARCHIVE"] = str(archive)
        dependency.ensure(root)
    print("Pinned infrastructure restored using read-only repository access")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
