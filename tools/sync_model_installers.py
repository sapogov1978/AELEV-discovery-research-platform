#!/usr/bin/env python3
"""Generate tracked model entry points and their pinned source inventories."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from model_station_installer.installer import model_name
from package_model_stations import OWNERS, public_path

TEMPLATES = Path(__file__).resolve().parent / "model_station_installer"


def content(path: Path) -> tuple[bytes, bool]:
    raw = path.read_bytes()
    try:
        raw.decode("utf-8")
        text = b"\0" not in raw
    except UnicodeDecodeError:
        text = False
    return (raw.replace(b"\r\n", b"\n") if text else raw), text


def generated(root: Path) -> dict[str, bytes]:
    result = {}
    runtime = json.loads((TEMPLATES / "python-windows-lock.json").read_text())
    for owner, service in OWNERS.items():
        title = model_name(root / service, owner)
        prefix = f"models/{title}"
        paths = (
            subprocess.check_output(["git", "ls-files", "-z", "--", service], cwd=root)
            .decode()
            .split("\0")
        )
        files = {}
        for name in [
            *filter(None, paths),
            "tools/model_station_installer/installer.py",
        ]:
            if name.startswith(service + "/") and Path(name).relative_to(service).parts[
                0
            ] in {"test", "tests", "ui"}:
                continue
            if not public_path(name):
                raise ValueError("MODEL_INSTALLER_PRIVATE_SOURCE_FORBIDDEN")
            data, text = content(root / name)
            files[name] = {"sha256": hashlib.sha256(data).hexdigest(), "text": text}
        descriptor = {
            "schema_version": 1,
            "model_name": title,
            "owner": owner,
            "service_root": service,
            "python": runtime,
            "source_files": files,
        }
        result[prefix + "/Install.cmd"] = (
            (TEMPLATES / "CheckoutInstall.cmd")
            .read_bytes()
            .replace(b"\r\n", b"\n")
            .replace(b"\n", b"\r\n")
        )
        result[prefix + "/_files/bootstrap.py"] = (
            TEMPLATES / "checkout.py"
        ).read_bytes()
        result[prefix + "/_files/model.json"] = (
            json.dumps(descriptor, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    errors = []
    outputs = generated(root)
    if args.check:
        errors.extend(
            path.relative_to(root).as_posix()
            for path in (root / "models").glob("*/*.cmd")
            if path.relative_to(root).as_posix() not in outputs
        )
    for name, expected in outputs.items():
        path = root / name
        if args.check:
            if not path.is_file() or path.read_bytes().replace(
                b"\r\n", b"\n"
            ) != expected.replace(b"\r\n", b"\n"):
                errors.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(expected)
    if errors:
        print("Model installer entries are stale: " + ", ".join(errors))
        return 1
    print("Model installer entries and canonical source inventories verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
