"""Prepare a model installation from a checkout without Git or system Python."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath


def source_bytes(path: Path, text: bool) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError("SOURCE_FILE_INVALID")
    data = path.read_bytes()
    return data.replace(b"\r\n", b"\n") if text else data


def prepare(root: Path, repository: Path) -> None:
    internal = root / "_files"
    if any(
        path.is_symlink() or path.is_junction()
        for path in (internal, root, *root.parents)
    ):
        raise ValueError("INSTALL_DIRECTORY_LINK_FORBIDDEN")
    descriptor = json.loads((internal / "model.json").read_text(encoding="utf-8"))
    service_prefix = descriptor["service_root"] + "/"
    if (internal / "package.json").exists():
        return  # Existing journal and payload are verified by the installer.
    bundled = {}
    if "source_bundle" in descriptor:
        record = descriptor["source_bundle"]
        if record["path"] != "_files/source.zip":
            raise ValueError("SOURCE_BUNDLE_PATH_INVALID")
        raw = source_bytes(root / record["path"], False)
        if hashlib.sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError("SOURCE_BUNDLE_CHANGED")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            total = 0
            for member in archive.infolist():
                total += member.file_size
                if (
                    member.filename not in descriptor["source_files"]
                    or not member.filename.startswith(service_prefix)
                    or member.filename in bundled
                    or total > 64 * 1024 * 1024
                ):
                    raise ValueError("SOURCE_BUNDLE_MEMBER_INVALID")
                bundled[member.filename] = archive.read(member)
    for name, record in descriptor["source_files"].items():
        relative = PurePosixPath(name)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in name
            or ":" in name
        ):
            raise ValueError("SOURCE_PATH_INVALID")
        data = (
            bundled[name]
            if name in bundled
            else source_bytes(repository / name, record["text"])
        )
        if hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError("SOURCE_CHANGED")
        if name.startswith(service_prefix):
            destination = internal / "payload/service" / name[len(service_prefix) :]
        elif name == "tools/model_station_installer/installer.py":
            destination = internal / "installer.py"
        else:
            raise ValueError("SOURCE_OWNER_MISMATCH")
        if any(
            path.is_symlink() or path.is_junction()
            for path in (destination, *destination.parents)
        ):
            raise ValueError("PAYLOAD_LINK_FORBIDDEN")
        if destination.exists() and destination.read_bytes() != data:
            raise ValueError("EXISTING_PAYLOAD_CHANGED")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    folder = (
        "host-runtime"
        if descriptor["owner"] == "advance-screening"
        else "compute-runtime"
    )
    for runtime in (internal / "python").iterdir():
        if runtime.is_dir() and (runtime / "python313._pth").is_file():
            (runtime / "python313._pth").write_bytes(
                f"python313.zip\n.\n../../payload/service/{folder}\n".encode()
            )
    manifest = {
        "schema_version": 1,
        "kind": "WINDOWS_MODEL_STATION_INSTALLER",
        "owner": descriptor["owner"],
        "model_name": descriptor["model_name"],
        "source_kind": "PINNED_CHECKOUT",
        "source_release": descriptor.get("source_release"),
        "runtime_admission": "NOT_EVALUATED",
        "personalized": (internal / "connection").is_dir(),
        "files": {
            path.relative_to(root).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in sorted(root.rglob("*"))
            if path.is_file()
            and "state" not in path.relative_to(root).parts
            and "__pycache__" not in path.relative_to(root).parts
            and path.name != "package.pending"
        },
    }
    temporary = internal / "package.pending"
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, internal / "package.json")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        if sys.platform != "win32":
            raise ValueError("WINDOWS_REQUIRED")
        root = Path(sys.argv[1]).resolve()
        prepare(root, root.parents[1])
        return subprocess.run(
            [sys.executable, "-I", str(root / "_files/installer.py"), str(root)],
            check=False,
        ).returncode
    except (OSError, ValueError, KeyError, TypeError):
        print(
            "Не удалось подготовить установку. Нужен полный неизменённый репозиторий; получите его заново и запустите этот же файл."
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
