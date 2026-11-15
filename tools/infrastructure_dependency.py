#!/usr/bin/env python3
"""Resolve a pinned infrastructure release without replacing local state."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
import re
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
    return validate_lock(value)


def validate_lock(value: dict) -> dict:
    if (
        value.get("schema_version") not in {1, 2}
        or value.get("repository") not in {REPOSITORY, LEGACY_REPOSITORY}
        or not isinstance(value.get("files"), dict)
        or not value["files"]
        or re.fullmatch(r"[0-9a-f]{64}", value.get("archive_sha256", "")) is None
        or re.fullmatch(r"[0-9a-f]{40}", value.get("source_commit", "")) is None
        or not isinstance(value.get("version"), str)
        or not value["version"]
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
            or re.fullmatch(r"[0-9a-f]{64}", record.get("sha256", "")) is None
            or not isinstance(record.get("text"), bool)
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
        api_asset = "/repos/" + lock["repository"] + "/releases/assets/"
        release_asset = (
            "/"
            + lock["repository"]
            + "/releases/download/v"
            + lock["version"]
            + "/AELEV-platform-infrastructure-"
            + lock["version"]
            + ".zip"
        )
        valid_asset = (
            parsed.netloc == "api.github.com"
            and parsed.path.startswith(api_asset)
            and parsed.path[len(api_asset) :].isdigit()
        ) or (parsed.netloc == "github.com" and parsed.path == release_asset)
        if (
            parsed.scheme != "https"
            or not valid_asset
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


def identity(lock: dict) -> dict:
    return {
        key: lock[key]
        for key in ("repository", "version", "source_commit", "archive_sha256")
    }


@contextmanager
def operation(root: Path):
    """Serialize consumers sharing one installation as well as one checkout."""
    guards = (
        root / "runtime/dependencies/infrastructure.lock",
        home(root) / "runtime/dependency-operation.lock",
    )
    acquired = []
    try:
        for guard in guards:
            no_links(guard)
            guard.parent.mkdir(parents=True, exist_ok=True)
            try:
                guard.mkdir()
            except FileExistsError:
                raise ValueError("INFRASTRUCTURE_DEPENDENCY_BUSY") from None
            acquired.append(guard)
        yield
    finally:
        for guard in reversed(acquired):
            guard.rmdir()


def pending_upgrade(installation: Path) -> bool:
    pointer = installation / "runtime/dependency-upgrade.json"
    no_links(pointer)
    if not pointer.exists():
        return False
    value = json.loads(pointer.read_text())
    journal = installation / "runtime/dependency-migrations" / value["journal"]
    no_links(journal)
    if journal.parent != installation / "runtime/dependency-migrations":
        raise ValueError("INFRASTRUCTURE_UPGRADE_JOURNAL_INVALID")
    return json.loads(journal.read_text())["state"] not in {"APPLIED", "ROLLED_BACK"}


def upgrade(root: Path, previous_lock: Path, *, rollback: bool = False) -> Path:
    # Keep the cold-install module usable in both package and direct CLI modes.
    if __package__:
        from .infrastructure_upgrade import migrate
    else:
        from infrastructure_upgrade import migrate
    return migrate(root, previous_lock, rollback=rollback)


def ensure(root: Path) -> Path:
    lock = load(root)
    installation = home(root)
    no_links(installation)
    marker = installation / "runtime/dependency.json"
    no_links(marker)
    with operation(root):
        no_links(marker)
        if pending_upgrade(installation):
            raise ValueError("INFRASTRUCTURE_UPGRADE_PENDING")
        if marker.exists() and json.loads(marker.read_text()) != identity(lock):
            raise ValueError("INFRASTRUCTURE_UPGRADE_REQUIRES_EXPLICIT_MIGRATION")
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
        marker.parent.mkdir(parents=True, exist_ok=True)
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as stream:
                json.dump(identity(lock), stream, indent=2)
                stream.write("\n")
    return installation


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--upgrade-from", type=Path)
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    args = parser.parse_args()
    if (args.rollback and not args.upgrade_from) or (args.check and args.upgrade_from):
        parser.error("--rollback requires --upgrade-from; --check cannot migrate")
    try:
        root = args.root.resolve()
        if args.upgrade_from:
            upgrade(root, args.upgrade_from.resolve(), rollback=args.rollback)
        elif args.check:
            marker = home(root) / "runtime/dependency.json"
            no_links(marker)
            if pending_upgrade(home(root)):
                raise ValueError("INFRASTRUCTURE_UPGRADE_PENDING")
            if not marker.is_file() or json.loads(marker.read_text()) != identity(
                load(root)
            ):
                raise ValueError("INFRASTRUCTURE_DEPENDENCY_IDENTITY_MISMATCH")
            if verify(root):
                raise ValueError("INFRASTRUCTURE_NOT_INSTALLED")
        else:
            ensure(root)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        print(
            "Infrastructure dependency unavailable; inspect release access, pinned archive, source integrity and migration journal.",
            file=sys.stderr,
        )
        return 2
    print("Infrastructure dependency operation completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
