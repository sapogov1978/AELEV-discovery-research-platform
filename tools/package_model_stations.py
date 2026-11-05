#!/usr/bin/env python3
"""Build and verify source-only station kits; never install or start a model."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

import infrastructure_dependency

OWNERS = {
    "translator": "services/infrastructure/translator-service",
    "advance-screening": "services/discovery-engine/advance-screening",
    "deep-screening": "services/discovery-engine/deep-screening",
}
GUIDE = "docs/operations/model-stations.md"
VERIFIER = "tools/package_model_stations.py"
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024


def safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name) and not (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or ":" in name
        or path.as_posix() != name
        or any(ord(char) < 32 for char in name)
    )


def public_path(name: str) -> bool:
    path = PurePosixPath(name)
    return safe_name(name) and not (
        any(part in {".git", ".venv", "node_modules", "runtime"} for part in path.parts)
        or (
            (path.name.startswith(".env") or path.name.endswith(".env"))
            and not path.name.endswith(".example")
        )
        or path.suffix.lower()
        in {".key", ".pem", ".p12", ".pfx", ".gguf", ".safetensors"}
        or ("secrets" in path.parts and path.suffix != ".md")
    )


def archive_files(archive: Path | io.BytesIO) -> dict[str, bytes]:
    """Inspect regular files without extracting or following archive links."""
    files: dict[str, bytes] = {}
    total = 0
    options = (
        {"fileobj": archive} if isinstance(archive, io.BytesIO) else {"name": archive}
    )
    with tarfile.open(mode="r:*", **options) as stream:
        for member in stream:
            if member.isdir() and safe_name(member.name.rstrip("/")):
                continue
            if (
                not member.isfile()
                or not public_path(member.name)
                or member.name in files
                or not 0 <= member.size <= MAX_FILE_BYTES
            ):
                raise ValueError("STATION_PACKAGE_UNSAFE_MEMBER")
            total += member.size
            if total > MAX_TOTAL_BYTES:
                raise ValueError("STATION_PACKAGE_TOO_LARGE")
            content = stream.extractfile(member)
            if content is None:
                raise ValueError("STATION_PACKAGE_MISSING_CONTENT")
            files[member.name] = content.read()
    return files


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def owner_files(root: Path, service: str) -> dict[str, bytes]:
    if service.startswith("services/infrastructure/"):
        installation = infrastructure_dependency.ensure(root)
        lock = infrastructure_dependency.load(root)
        return {
            name: (
                installation / name[len(infrastructure_dependency.PREFIX) :]
            ).read_bytes()
            for name in lock["files"]
            if name.startswith(service + "/")
        }
    source = subprocess.check_output(
        ["git", "archive", "--format=tar", "HEAD", service], cwd=root
    )
    return archive_files(io.BytesIO(source))


def verify(archive: Path) -> dict:
    files = archive_files(archive)
    manifest = json.loads(files.pop("PACKAGE.json"))
    if (
        manifest.get("schema_version") != 1
        or manifest.get("kind") != "MODEL_STATION_SOURCE_KIT"
        or manifest.get("owner") not in OWNERS
        or manifest.get("runtime_admission") != "NOT_EVALUATED"
        or manifest.get("files") != {name: digest(data) for name, data in files.items()}
    ):
        raise ValueError("STATION_PACKAGE_MANIFEST_MISMATCH")
    return manifest


def build(root: Path, output: Path, owners: list[str]) -> list[dict]:
    # Use the existing canonical scan, including its reviewed synthetic test fixtures.
    subprocess.run(
        [sys.executable, str(root / "tools/check_secrets.py"), str(root)], check=True
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    output.mkdir(parents=True, exist_ok=False)
    reports = []
    for owner in owners:
        service = OWNERS[owner]
        if not service.startswith("services/infrastructure/"):
            subprocess.run(
                ["git", "diff", "--exit-code", "HEAD", "--", service],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
            )
        files = owner_files(root, service)
        for name in (GUIDE, VERIFIER):
            path = root / name
            if path.is_symlink():
                raise ValueError("STATION_PACKAGE_SYMLINK_FORBIDDEN")
            files[name] = path.read_bytes()
        files["README.md"] = (
            f"# Вычислительная станция: {owner}\n\n"
            f"Исходный commit: `{revision}`. Рабочий каталог установщика: `{service}`.\n\n"
            "Пакет содержит исходники, закреплённые зависимости, установочные входы и документацию. "
            "Образы и веса в него не входят; рабочие секреты и состояние установки не копируются. "
            "Фикстуры тестов являются синтетическими. Подпись выпуска, аппаратный допуск и сквозной запуск не подтверждены.\n\n"
            "Порядок проверки, установки и отдельной передачи удостоверений: "
            "[инструкция](docs/operations/model-stations.md). "
            "Подготовка пакета не разрешает включение обработки очередей.\n"
        ).encode()
        manifest = {
            "schema_version": 1,
            "kind": "MODEL_STATION_SOURCE_KIT",
            "owner": owner,
            "service_root": service,
            "source_commit": revision,
            "infrastructure_release": infrastructure_dependency.load(root)[
                "source_commit"
            ]
            if owner == "translator"
            else None,
            "supplemental_files": [GUIDE, VERIFIER],
            "runtime_admission": "NOT_EVALUATED",
            "files": {name: digest(data) for name, data in sorted(files.items())},
        }
        files["PACKAGE.json"] = (
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        ).encode()
        archive = output / f"drp-{owner}-station-{revision[:12]}.tar.gz"
        with archive.open("xb") as destination:
            with gzip.GzipFile(
                fileobj=destination, mode="wb", filename="", mtime=0
            ) as compressed:
                with tarfile.open(fileobj=compressed, mode="w") as stream:
                    for name, content in sorted(files.items()):
                        member = tarfile.TarInfo(name)
                        member.size = len(content)
                        member.mode = 0o644
                        stream.addfile(member, io.BytesIO(content))
        verify(archive)
        sha256 = digest(archive.read_bytes())
        archive.with_suffix(archive.suffix + ".sha256").write_text(
            f"{sha256}  {archive.name}\n"
        )
        reports.append(
            {
                "owner": owner,
                "archive": archive.name,
                "sha256": sha256,
                "files": len(manifest["files"]),
                "runtime_admission": "NOT_EVALUATED",
            }
        )
    (output / "PACKAGES.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2) + "\n"
    )
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    package = commands.add_parser("build")
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--owner", choices=OWNERS, action="append")
    check = commands.add_parser("verify")
    check.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "verify":
            manifest = verify(args.archive)
            print(
                json.dumps(
                    {
                        "owner": manifest["owner"],
                        "integrity": "VERIFIED",
                        "runtime_admission": manifest["runtime_admission"],
                    }
                )
            )
        else:
            root = Path(__file__).resolve().parents[1]
            print(
                json.dumps(
                    build(root, args.output, args.owner or list(OWNERS)), indent=2
                )
            )
    except (
        OSError,
        ValueError,
        KeyError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(2, f"STATION_PACKAGE_FAILED: {error.__class__.__name__}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
