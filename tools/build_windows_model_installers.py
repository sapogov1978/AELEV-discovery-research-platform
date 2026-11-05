#!/usr/bin/env python3
"""Build operator folders with one Windows entry and a private implementation."""

from __future__ import annotations

import argparse
import http.client
import io
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from package_model_stations import OWNERS, archive_files, digest, safe_name
from model_station_installer.installer import model_name

TEMPLATES = Path(__file__).resolve().parent / "model_station_installer"


def runtime(architecture: str, cache: Path) -> bytes:
    lock = json.loads((TEMPLATES / "python-windows-lock.json").read_text())
    item = lock["architectures"][architecture]
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{item['sha256']}.zip"
    if path.exists():
        content = path.read_bytes()
    else:
        url = urlsplit(item["url"])
        if (
            url.scheme != "https"
            or url.netloc != "www.python.org"
            or not url.path.startswith("/ftp/python/3.13.7/")
            or url.query
            or url.fragment
        ):
            raise ValueError("WINDOWS_PYTHON_SOURCE_INVALID")
        client = http.client.HTTPSConnection("www.python.org", timeout=120)
        try:
            client.request("GET", url.path)
            response = client.getresponse()
            if response.status != 200:
                raise ValueError("WINDOWS_PYTHON_DOWNLOAD_FAILED")
            content = response.read(32 * 1024 * 1024)
        finally:
            client.close()
        if digest(content) != item["sha256"]:
            raise ValueError("WINDOWS_PYTHON_DIGEST_MISMATCH")
        path.write_bytes(content)
    if digest(content) != item["sha256"]:
        raise ValueError("WINDOWS_PYTHON_DIGEST_MISMATCH")
    return content


def runtime_files(content: bytes, service: str, owner: str) -> dict[str, bytes]:
    files = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for item in archive.infolist():
            if item.is_dir():
                continue
            if (
                not safe_name(item.filename)
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.file_size > 32 * 1024 * 1024
                or item.filename in files
            ):
                raise ValueError("WINDOWS_PYTHON_UNSAFE_ARCHIVE")
            files[item.filename] = archive.read(item)
    if not {"python.exe", "python313.dll", "python313.zip", "python313._pth"} <= set(
        files
    ):
        raise ValueError("WINDOWS_PYTHON_INCOMPLETE")
    folder = "host-runtime" if owner == "advance-screening" else "compute-runtime"
    # The official embedded interpreter uses an isolated ._pth. Add only this
    # owner's canonical script folder, so its sibling imports work without pip.
    files["python313._pth"] = (
        f"python313.zip\n.\n../../payload/service/{folder}\n".encode()
    )
    return files


def write_zip(folder: Path, destination: Path) -> None:
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        hidden = zipfile.ZipInfo(f"{folder.name}/_files/", (2025, 1, 1, 0, 0, 0))
        hidden.create_system = 0
        hidden.external_attr = 0x12  # DOS directory + hidden, understood by Explorer.
        archive.writestr(hidden, b"")
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                name = f"{folder.name}/{path.relative_to(folder).as_posix()}"
                info = zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0))
                info.create_system = 0
                info.external_attr = 0x02 if "/_files/" in name else 0x20
                archive.writestr(
                    info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED
                )


def build(
    root: Path,
    output: Path,
    owners: list[str],
    cache: Path,
    connection: Path | None = None,
) -> list[dict]:
    if connection is not None and len(owners) != 1:
        raise ValueError("PERSONALIZED_INSTALLER_REQUIRES_ONE_OWNER")
    subprocess.run(
        [sys.executable, str(root / "tools/check_secrets.py"), str(root)], check=True
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    runtimes = {
        architecture: runtime(architecture, cache)
        for architecture in ("amd64", "arm64")
    }
    output.mkdir(parents=True, exist_ok=False)
    reports = []
    for owner in owners:
        service = OWNERS[owner]
        subprocess.run(
            ["git", "diff", "--exit-code", "HEAD", "--", service],
            cwd=root,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        files = archive_files(
            io.BytesIO(
                subprocess.check_output(
                    ["git", "archive", "--format=tar", revision, service], cwd=root
                )
            )
        )
        title = model_name(root / service, owner)
        if not safe_name(title) or "/" in title:
            raise ValueError("MODEL_FOLDER_NAME_INVALID")
        folder = output / title
        folder.mkdir()
        payload = folder / "_files/payload/service"
        for name, content in files.items():
            relative = Path(name).relative_to(service)
            if relative.parts[0] in {"test", "tests", "ui"}:
                continue
            path = payload / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        internal = folder / "_files"
        (internal / "installer.py").write_bytes(
            (TEMPLATES / "installer.py").read_bytes()
        )
        (internal / "python-windows-lock.json").write_bytes(
            (TEMPLATES / "python-windows-lock.json").read_bytes()
        )
        launcher = (TEMPLATES / "Install.cmd").read_text(encoding="utf-8")
        (folder / "Установить.cmd").write_bytes(
            launcher.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
        )
        for architecture, content in runtimes.items():
            for name, data in runtime_files(content, service, owner).items():
                path = internal / "python" / architecture / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        if connection is not None:
            if connection.is_symlink() or not connection.is_dir():
                raise ValueError("CONNECTION_DIRECTORY_INVALID")
            for path in connection.rglob("*"):
                if (
                    path.is_symlink()
                    or not (path.is_dir() or path.is_file())
                    or (path.is_file() and path.stat().st_size > 2 * 1024 * 1024)
                ):
                    raise ValueError("CONNECTION_SYMLINK_FORBIDDEN")
            shutil.copytree(connection, internal / "connection")
        manifest = {
            "schema_version": 1,
            "kind": "WINDOWS_MODEL_STATION_INSTALLER",
            "owner": owner,
            "model_name": title,
            "source_commit": revision,
            "personalized": connection is not None,
            "runtime_admission": "NOT_EVALUATED",
            "files": {
                path.relative_to(folder).as_posix(): digest(path.read_bytes())
                for path in sorted(folder.rglob("*"))
                if path.is_file()
            },
        }
        (internal / "package.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        archive = output / f"{folder.name}.zip"
        write_zip(folder, archive)
        report = {
            "owner": owner,
            "folder": folder.name,
            "entry": "Установить.cmd",
            "archive": archive.name,
            "sha256": digest(archive.read_bytes()),
            "personalized": manifest["personalized"],
            "runtime_admission": "NOT_EVALUATED",
        }
        reports.append(report)
    (output / "PACKAGES.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--owner", choices=OWNERS, action="append")
    parser.add_argument("--connection-dir", type=Path)
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(tempfile.gettempdir()) / "drp-windows-python-cache",
    )
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                build(
                    Path(__file__).resolve().parents[1],
                    args.output,
                    args.owner or list(OWNERS),
                    args.cache,
                    args.connection_dir,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile):
        parser.exit(2, "WINDOWS_INSTALLER_BUILD_FAILED\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
