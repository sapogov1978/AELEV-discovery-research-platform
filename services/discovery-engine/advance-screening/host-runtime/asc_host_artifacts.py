"""Owner-local immutable installation artifacts and secret files."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any


def child_environment() -> dict[str, str]:
    """Pass native toolchain settings, never arbitrary host credentials."""
    names = {
        "PATH",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "SDKROOT",
        "DEVELOPER_DIR",
        "INCLUDE",
        "LIB",
        "LIBPATH",
        "VCToolsInstallDir",
        "VCINSTALLDIR",
        "WindowsSdkDir",
        "WindowsSDKVersion",
        "CUDA_PATH",
        "CUDA_HOME",
        "LANG",
        "LC_ALL",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
    }
    return {name: value for name, value in os.environ.items() if name in names}


def digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("ARTIFACT_MUST_BE_REGULAR_FILE")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_private(path: Path, limit: int = 1048576) -> bytes:
    """Read one stable owned artifact, never a symlink, device or FIFO."""
    check_private(path)
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size > limit
        ):
            raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    current = path.stat(follow_symlinks=False)
    fields = (
        "st_dev",
        "st_ino",
        "st_size",
        "st_mtime_ns",
        "st_ctime_ns",
        "st_mode",
        "st_uid",
        "st_gid",
        "st_nlink",
    )
    if len(raw) > limit or any(
        getattr(before, k) != getattr(after, k)
        or getattr(before, k) != getattr(current, k)
        for k in fields
    ):
        raise ValueError("PRIVATE_OWNED_ARTIFACT_CHANGED")
    check_private(path)
    return raw


def windows_private(path: Path, directory: bool, *, create: bool = False) -> None:
    """Protect only current-user local NTFS objects; never take ownership."""
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")
    inheritance = "ContainerInherit,ObjectInherit" if directory else "None"
    setup = ""
    if create:
        setup = (
            "$acl.SetAccessRuleProtection($true,$false); "
            "foreach ($rule in @($acl.Access)) { "
            "[void]$acl.RemoveAccessRuleSpecific($rule) }; "
            "$rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl',"
            f"'{inheritance}','None','Allow'); $acl.AddAccessRule($rule); "
            "Set-Acl -LiteralPath $path -AclObject $acl -ErrorAction Stop; "
            "$acl=Get-Acl -LiteralPath $path -ErrorAction Stop; "
        )
    script = (
        "$ErrorActionPreference='Stop'; $path='" + str(path).replace("'", "''") + "'; "
        "$item=Get-Item -LiteralPath $path -Force -ErrorAction Stop; "
        "if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) "
        "{ throw 'REPARSE' }; "
        "$drive=[IO.DriveInfo]::new([IO.Path]::GetPathRoot($path)); "
        "if ($drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') "
        "{ throw 'NTFS' }; "
        "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User; "
        "$acl=Get-Acl -LiteralPath $path -ErrorAction Stop; "
        "if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value "
        "-ne $sid.Value) { throw 'OWNER' }; "
        + setup
        + "$rules=@($acl.GetAccessRules($true,$true,"
        "[Security.Principal.SecurityIdentifier])); "
        "if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 "
        "-or $rules[0].IdentityReference.Value -ne $sid.Value "
        "-or $rules[0].IsInherited -or $rules[0].AccessControlType -ne 'Allow' "
        "-or $rules[0].FileSystemRights -ne 'FullControl' "
        f"-or $rules[0].InheritanceFlags -ne '{inheritance}' "
        "-or $rules[0].PropagationFlags -ne 'None') { throw 'ACL' }; "
        "[Console]::Write('PRIVATE')"
    )
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16le")).decode(),
        ],
        capture_output=True,
        check=False,
        timeout=20,
        env=child_environment(),
    )
    if result.returncode or result.stdout != b"PRIVATE":
        raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")


def check_private(path: Path, directory: bool = False) -> None:
    """Verify without repairing drift or treating Windows mode bits as ACLs."""
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")
    info = path.stat(follow_symlinks=False)
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    if not valid:
        raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")
    if os.name == "nt":
        windows_private(path, directory)
    elif info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != (
        0o700 if directory else 0o600
    ):
        raise ValueError("PRIVATE_OWNED_ARTIFACT_REQUIRED")


def private(path: Path, directory: bool = False) -> None:
    if os.name == "nt":
        windows_private(path, directory, create=True)
    else:
        path.chmod(0o700 if directory else 0o600)


def save(path: Path, value: dict[str, Any]) -> None:
    if path.is_symlink():
        raise ValueError("CONFIG_SYMLINK_FORBIDDEN")
    descriptor, temporary = tempfile.mkstemp(prefix=".config-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        private(Path(temporary))
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def owner_root(root: Path, *, read_only: bool = False) -> Path:
    if root.is_symlink() or root.resolve() in {
        Path.home().resolve(),
        Path(root.anchor),
        Path.cwd().resolve(),
    }:
        raise ValueError("UNSAFE_INSTALL_ROOT")
    marker = root / "owner.json"
    if root.exists() and any(root.iterdir()) and not marker.is_file():
        raise ValueError("REFUSING_FOREIGN_INSTALL_DIRECTORY")
    if marker.exists() and (
        marker.is_symlink()
        or json.loads(marker.read_text())
        != {
            "owner": "advance-screening",
            "schema_version": 1,
        }
    ):
        raise ValueError("INSTALL_OWNER_MISMATCH")
    if read_only:
        if (
            not root.is_dir()
            or not marker.is_file()
            or any(p.is_symlink() for p in (root, *root.parents))
        ):
            raise ValueError("INSTALL_READ_ONLY_ROOT_INVALID")
        check_private(root, directory=True)
        check_private(marker)
        return root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32" and root.stat().st_uid != os.getuid():
        raise ValueError("INSTALL_USER_MISMATCH")
    private(root, directory=True)
    if not marker.exists():
        save(marker, {"owner": "advance-screening", "schema_version": 1})
    return root.resolve()


def api_key(root: Path) -> Path:
    path = root / "api.key"
    if path.is_symlink():
        raise ValueError("SECRET_SYMLINK_FORBIDDEN")
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(secrets.token_urlsafe(48))
        private(path)
    if not 32 <= len(path.read_text().strip()) <= 256:
        raise ValueError("API_KEY_INVALID")
    private(path)
    return path


@contextlib.contextmanager
def instance_lock(root: Path, name: str) -> Generator[int]:
    path = root / name
    if path.is_symlink():
        raise ValueError("LOCK_SYMLINK_FORBIDDEN")
    with path.open("a+b") as stream:
        private(path)
        if sys.platform == "win32":
            import msvcrt

            stream.write(b"0")
            stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield stream.fileno()
        finally:
            if sys.platform == "win32":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def verify_model(model: dict[str, Any], path: Path) -> None:
    if path.stat().st_size != model["bytes"] or digest(path) != model["sha256"]:
        raise ValueError("MODEL_DIGEST_MISMATCH")


def fetch_model(model: dict[str, Any], directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    filename = model["file"]
    if not isinstance(filename, str) or Path(filename).name != filename:
        raise ValueError("MODEL_FILENAME_INVALID")
    destination = directory / filename
    if destination.exists() or destination.is_symlink():
        verify_model(model, destination)
        return destination.resolve()
    temporary = directory / (filename + ".host-download")
    if temporary.exists() or temporary.is_symlink():
        raise ValueError("PARTIAL_MODEL_PRESERVED_INSPECT_BEFORE_RETRY")
    url = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{model['file']}"
    with (
        urllib.request.urlopen(url, timeout=90) as response,
        temporary.open("xb") as stream,
    ):
        size = 0
        while block := response.read(1024 * 1024):
            size += len(block)
            if size > model["bytes"]:
                raise ValueError("MODEL_DOWNLOAD_EXCEEDS_PINNED_SIZE")
            stream.write(block)
        stream.flush()
        os.fsync(stream.fileno())
    verify_model(model, temporary)
    temporary.replace(destination)
    return destination.resolve()
