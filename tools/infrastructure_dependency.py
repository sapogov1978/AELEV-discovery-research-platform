#!/usr/bin/env python3
"""Resolve a pinned infrastructure release without replacing local state."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

PREFIX = "services/infrastructure/"
REPOSITORY = "sapogov1978/AELEV-platform-infrastructure"
LEGACY_REPOSITORY = "sapogov1978/platform-infrastructure"
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024


def digest(data: bytes, text: bool = False) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n") if text else data).hexdigest()


def load(root: Path) -> dict:
    value = json.loads((root / "dependencies/infrastructure.lock.json").read_text())
    if (
        value.get("schema_version") not in {1, 2}
        or value.get("repository") not in {REPOSITORY, LEGACY_REPOSITORY}
        or not isinstance(value.get("files"), dict)
        or not value["files"]
        or len(value.get("archive_sha256", "")) != 64
    ):
        raise ValueError("INFRASTRUCTURE_LOCK_INVALID")
    if value["schema_version"] == 2 and value.get("excluded_roots") != [
        ".codex",
        "graphify-out",
    ]:
        raise ValueError("INFRASTRUCTURE_LOCK_EXCLUSIONS_INVALID")
    for name, record in value["files"].items():
        relative = PurePosixPath(name)
        if (
            not name
            or relative.is_absolute()
            or relative.as_posix() == "."
            or (value["schema_version"] == 1 and not name.startswith(PREFIX))
            or (value["schema_version"] == 2 and name.startswith(PREFIX))
            or relative.as_posix() != name
            or ".." in relative.parts
            or "\\" in name
            or ":" in name
            or any(ord(character) < 32 for character in name)
            or len(record.get("sha256", "")) != 64
        ):
            raise ValueError("INFRASTRUCTURE_LOCK_PATH_INVALID")
    return value


def relative_path(lock: dict, name: str) -> str:
    return name[len(PREFIX) :] if lock["schema_version"] == 1 else name


def service_inventory(root: Path, service: str) -> dict:
    lock = load(root)
    return {
        PREFIX + relative_path(lock, name): record
        for name, record in lock["files"].items()
        if (PREFIX + relative_path(lock, name)).startswith(service + "/")
    }


def home(root: Path) -> Path:
    configured = os.environ.get("DRP_INFRASTRUCTURE_HOME")
    return (
        Path(configured).absolute() if configured else root / "services/infrastructure"
    )


def no_links(path: Path) -> None:
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or (
            hasattr(candidate, "is_junction") and candidate.is_junction()
        ):
            raise ValueError("INFRASTRUCTURE_PATH_LINK_FORBIDDEN")


class PrivateRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        result = super().redirect_request(request, fp, code, message, headers, new_url)
        if result is not None:
            if urllib.parse.urlsplit(new_url).scheme != "https":
                raise ValueError("INFRASTRUCTURE_REDIRECT_INVALID")
            if (
                urllib.parse.urlsplit(new_url).netloc
                != urllib.parse.urlsplit(request.full_url).netloc
            ):
                result.remove_header("Authorization")
        return result


def download(lock: dict) -> bytes:
    local = os.environ.get("DRP_INFRASTRUCTURE_ARCHIVE")
    if local:
        path = Path(local)
        if path.stat().st_size > MAX_ARCHIVE:
            raise ValueError("INFRASTRUCTURE_ARCHIVE_TOO_LARGE")
        data = path.read_bytes()
    else:
        url = lock["archive_url"]
        parsed = urllib.parse.urlsplit(url)
        expected = "/repos/" + lock["repository"] + "/releases/assets/"
        if (
            parsed.scheme != "https"
            or parsed.netloc != "api.github.com"
            or not parsed.path.startswith(expected)
            or not parsed.path[len(expected) :].isdigit()
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("INFRASTRUCTURE_RELEASE_URL_INVALID")
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token and shutil.which("gh"):
            result = subprocess.run(
                ["gh", "auth", "token", "--hostname", "github.com"],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0:
                token = result.stdout.strip()
        headers = {"Accept": "application/octet-stream", "User-Agent": "drp-dependency"}
        if token:
            headers["Authorization"] = "Bearer " + token
        opener = urllib.request.build_opener(PrivateRedirect())
        try:
            with opener.open(
                urllib.request.Request(url, headers=headers), timeout=120
            ) as response:
                data = response.read(MAX_ARCHIVE + 1)
        except urllib.error.HTTPError as error:
            raise ValueError(
                "INFRASTRUCTURE_DOWNLOAD_DENIED: authenticate with gh auth login or provide GH_TOKEN locally"
            ) from error
    if len(data) > MAX_ARCHIVE or digest(data) != lock["archive_sha256"]:
        raise ValueError("INFRASTRUCTURE_ARCHIVE_DIGEST_MISMATCH")
    return data


def unpack(data: bytes, lock: dict) -> dict[str, tuple[bytes, int]]:
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.infolist():
            name = member.filename
            mode = member.external_attr >> 16
            if (
                name not in lock["files"]
                or name in files
                or member.is_dir()
                or stat.S_ISLNK(mode)
                or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                or member.file_size > 32 * 1024 * 1024
            ):
                raise ValueError("INFRASTRUCTURE_ARCHIVE_MEMBER_INVALID")
            total += member.file_size
            if total > MAX_TOTAL:
                raise ValueError("INFRASTRUCTURE_ARCHIVE_TOO_LARGE")
            content = archive.read(member)
            record = lock["files"][name]
            if digest(content, record["text"]) != record["sha256"]:
                raise ValueError("INFRASTRUCTURE_FILE_DIGEST_MISMATCH")
            files[name] = (content, 0o755 if mode & 0o111 else 0o644)
    if set(files) != set(lock["files"]):
        raise ValueError("INFRASTRUCTURE_ARCHIVE_INCOMPLETE")
    return files


def verify(root: Path, lock: dict | None = None) -> list[str]:
    lock = lock or load(root)
    installation = home(root)
    missing = []
    for name, record in lock["files"].items():
        path = installation / relative_path(lock, name)
        no_links(path)
        if not path.exists():
            missing.append(name)
        elif (
            not path.is_file()
            or digest(path.read_bytes(), record["text"]) != record["sha256"]
        ):
            raise ValueError(f"INFRASTRUCTURE_LOCAL_SOURCE_CHANGED: {name}")
    return missing


def ensure(root: Path) -> Path:
    lock = load(root)
    installation = home(root)
    no_links(installation)
    guard = root / "runtime/dependencies/infrastructure.lock"
    no_links(guard)
    guard.parent.mkdir(parents=True, exist_ok=True)
    try:
        guard.mkdir()
    except FileExistsError:
        raise ValueError("INFRASTRUCTURE_DEPENDENCY_BUSY") from None
    try:
        missing = verify(root, lock)
        if missing:
            # Validate the entire archive before writing any provider source.
            files = unpack(download(lock), lock)
            for name in missing:
                path = installation / relative_path(lock, name)
                no_links(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                content, mode = files[name]
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
            if verify(root, lock):
                raise ValueError("INFRASTRUCTURE_INSTALL_INCOMPLETE")
        marker = installation / "runtime/dependency.json"
        no_links(marker)
        marker.parent.mkdir(parents=True, exist_ok=True)
        identity = {
            key: lock[key]
            for key in ("repository", "version", "source_commit", "archive_sha256")
        }
        if marker.exists():
            if json.loads(marker.read_text()) != identity:
                raise ValueError("INFRASTRUCTURE_UPGRADE_REQUIRES_EXPLICIT_MIGRATION")
        else:
            with marker.open("x", encoding="utf-8") as stream:
                json.dump(identity, stream, indent=2)
                stream.write("\n")
    finally:
        guard.rmdir()
    return installation


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        if args.check:
            if verify(root):
                raise ValueError("INFRASTRUCTURE_NOT_INSTALLED")
        else:
            ensure(root)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        print(
            "Infrastructure dependency unavailable; authenticate to the private release or inspect the pinned local archive and source.",
            file=sys.stderr,
        )
        return 2
    print("Pinned infrastructure dependency verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
