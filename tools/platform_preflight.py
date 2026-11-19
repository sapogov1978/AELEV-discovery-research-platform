"""Check pinned platform sources, image signatures and declared placement."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPOSITORIES = {
    "infrastructure": "sapogov1978/AELEV-platform-infrastructure",
    "research-platform": "sapogov1978/AELEV-discovery-research-platform",
}
IMAGE_REPOSITORIES = {
    "translation-provider": "sapogov1978/AELEV-translation-provider",
    "advance-provider": "sapogov1978/AELEV-advance-screening-provider",
    "deep-provider": "sapogov1978/AELEV-deep-screening-provider",
    "postgresql-fencer": SOURCE_REPOSITORIES["infrastructure"],
}
IMAGE_ROLES = {
    "translation-provider": "platform-infrastructure/translation-provider",
    "advance-provider": "discovery-research-platform/advance-screening-compute-provider",
    "deep-provider": "discovery-research-platform/deep-screening-model-module",
    "postgresql-fencer": "platform-infrastructure/postgresql-fencer",
}


class PreflightError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def require(condition: bool, code: str) -> None:
    if not condition:
        raise PreflightError(code)


def read(path: Path) -> dict[str, Any]:
    require(path.is_file() and not path.is_symlink(), "PLATFORM_FILE_REQUIRED")
    require(path.stat().st_size <= 4 * 1024**2, "PLATFORM_JSON_TOO_LARGE")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            require(key not in result, "PLATFORM_DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    value = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(isinstance(value, dict), "PLATFORM_JSON_OBJECT_REQUIRED")
    return cast(dict[str, Any], value)


def canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(path: Path) -> str:
    require(path.is_file() and not path.is_symlink(), "PLATFORM_FILE_REQUIRED")
    require(path.stat().st_size <= 256 * 1024**2, "PLATFORM_FILE_TOO_LARGE")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_lock(path: Path) -> dict[str, Any]:
    lock = read(path)
    require(
        set(lock) == {"schema_version", "product", "sources", "images"}
        and type(lock["schema_version"]) is int
        and lock["schema_version"] == 1
        and lock["product"] == "discovery-research-platform",
        "PLATFORM_LOCK_INVALID",
    )
    for section, expected in (
        ("sources", SOURCE_REPOSITORIES),
        ("images", IMAGE_REPOSITORIES),
    ):
        rows = lock[section]
        require(isinstance(rows, list), "PLATFORM_LOCK_INVALID")
        ids = [row.get("id") for row in rows if isinstance(row, dict)]
        require(
            len(ids) == len(rows) == len(expected) and set(ids) == set(expected),
            "PLATFORM_RELEASE_SET_INVALID",
        )
        for row in rows:
            require(
                row.get("repository") == expected[row["id"]],
                "PLATFORM_REPOSITORY_INVALID",
            )
            require(
                isinstance(row.get("source_commit"), str)
                and re.fullmatch(r"[a-f0-9]{40}", row["source_commit"]) is not None,
                "PLATFORM_SOURCE_NOT_IMMUTABLE",
            )
            require(
                isinstance(row.get("version"), str)
                and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.\d+)?", row["version"])
                is not None,
                "PLATFORM_VERSION_INVALID",
            )
    for row in lock["sources"]:
        for key in ("archive_sha256", "manifest_sha256", "admission_sha256"):
            require(
                isinstance(row.get(key), str)
                and re.fullmatch(r"[a-f0-9]{64}", row[key]) is not None,
                "PLATFORM_SOURCE_DIGEST_INVALID",
            )
        base = (
            "https://github.com/"
            + row["repository"]
            + "/releases/download/v"
            + row["version"]
            + "/"
        )
        require(
            row.get("archive_url")
            == base + row["repository"].split("/")[1] + "-" + row["version"] + ".zip"
            or (
                "archive_url" in row
                and row["archive_url"] is None
                and row.get("admission_status") == "SOURCE_RELEASE_CANDIDATE"
            ),
            "PLATFORM_RELEASE_URL_INVALID",
        )
        require(
            row.get("admission_status")
            in {"RELEASE_ADMITTED", "SOURCE_RELEASE_CANDIDATE"},
            "PLATFORM_ADMISSION_INVALID",
        )
    roles: set[str] = set()
    for row in lock["images"]:
        package = row["repository"].split("/")[1].lower()
        if row["id"] == "postgresql-fencer":
            package += "-postgresql-fencing"
        require(
            isinstance(row.get("image"), str)
            and re.fullmatch(
                re.escape("ghcr.io/sapogov1978/" + package + "@sha256:")
                + r"[a-f0-9]{64}",
                row["image"],
            )
            is not None,
            "PLATFORM_IMAGE_NOT_IMMUTABLE",
        )
        workflow = (
            "postgresql-fencing-release.yml@refs/heads/main"
            if row["id"] == "postgresql-fencer"
            else "release.yml@refs/tags/v" + row["version"]
        )
        require(
            row.get("signature_identity")
            == "https://github.com/"
            + row["repository"]
            + "/.github/workflows/"
            + workflow
            and row.get("oidc_issuer") == "https://token.actions.githubusercontent.com",
            "PLATFORM_SIGNATURE_POLICY_INVALID",
        )
        require(
            row.get("role") == IMAGE_ROLES[row["id"]] and row["role"] not in roles,
            "PLATFORM_IMAGE_ROLE_DUPLICATE",
        )
        roles.add(row["role"])
    return lock


def verify_source(
    pin: dict[str, Any], source: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    require(
        set(source) == {"manifest", "archive", "admission", "root"},
        "PLATFORM_SOURCE_INPUT_INVALID",
    )
    paths = {
        name: Path(value) for name, value in source.items() if isinstance(value, str)
    }
    require(
        len(paths) == 4 and all(path.is_absolute() for path in paths.values()),
        "PLATFORM_SOURCE_PATH_INVALID",
    )
    for path in paths.values():
        require(
            not any(item.is_symlink() for item in (path, *path.parents)),
            "PLATFORM_SOURCE_LINK_FORBIDDEN",
        )
    for key, digest in (
        ("manifest", "manifest_sha256"),
        ("archive", "archive_sha256"),
        ("admission", "admission_sha256"),
    ):
        require(sha(paths[key]) == pin[digest], "PLATFORM_SOURCE_ARTIFACT_CHANGED")
    manifest, admission = read(paths["manifest"]), read(paths["admission"])
    require(
        manifest.get("schema_version") == 2
        and manifest.get("excluded_roots") == [".codex", "graphify-out"]
        and all(
            manifest.get(key) == pin[key]
            for key in ("repository", "version", "source_commit", "archive_sha256")
        )
        and admission.get("status") == pin["admission_status"]
        and admission.get("source_commit") == pin["source_commit"]
        and admission.get("version") == pin["version"]
        and admission.get("source_archive_sha256") == pin["archive_sha256"],
        "PLATFORM_SOURCE_ADMISSION_MISMATCH",
    )
    files = manifest.get("files")
    require(
        isinstance(files, dict) and 0 < len(files) <= 10000,
        "PLATFORM_SOURCE_INVENTORY_INVALID",
    )
    files = cast(dict[str, Any], files)
    source_root = paths["root"]
    require(source_root.is_dir(), "PLATFORM_SOURCE_ROOT_REQUIRED")
    with zipfile.ZipFile(paths["archive"]) as archive:
        require(
            set(archive.namelist()) == set(files)
            and len(archive.namelist()) == len(files),
            "PLATFORM_SOURCE_INVENTORY_MISMATCH",
        )
        for item in archive.infolist():
            relative = PurePosixPath(item.filename)
            require(
                not relative.is_absolute()
                and ".." not in relative.parts
                and "\\" not in item.filename
                and ":" not in item.filename
                and relative.as_posix() == item.filename
                and ".env" not in relative.parts,
                "PLATFORM_SOURCE_MEMBER_INVALID",
            )
            mode = item.external_attr >> 16
            require(
                stat.S_ISREG(mode)
                and stat.S_IMODE(mode) in {0o644, 0o755}
                and item.compress_type == zipfile.ZIP_STORED,
                "PLATFORM_SOURCE_MODE_INVALID",
            )
            target = source_root.joinpath(*relative.parts)
            require(
                target.is_file()
                and not target.is_symlink()
                and stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE(mode),
                "PLATFORM_SOURCE_TREE_CHANGED",
            )
            row = files[item.filename]
            for data in (archive.read(item), target.read_bytes()):
                canonical = data.replace(b"\r\n", b"\n") if row["text"] else data
                require(
                    hashlib.sha256(canonical).hexdigest() == row["sha256"],
                    "PLATFORM_SOURCE_TREE_CHANGED",
                )
    actual = set()
    for path in source_root.rglob("*"):
        require(not path.is_symlink(), "PLATFORM_SOURCE_LINK_FORBIDDEN")
        if path.is_file():
            actual.add(path.relative_to(source_root).as_posix())
        else:
            require(path.is_dir(), "PLATFORM_SOURCE_MEMBER_INVALID")
    require(actual == set(files), "PLATFORM_SOURCE_TREE_CHANGED")
    return source_root, admission


def check_fencer_admission(lock: dict[str, Any], admission: dict[str, Any]) -> None:
    fencer = next(row for row in lock["images"] if row["id"] == "postgresql-fencer")
    component = admission.get("ssh_fencer_image_admission")
    require(
        isinstance(component, dict)
        and component.get("status") == "COMPONENT_IMAGE_ADMITTED"
        and component.get("image") == fencer["image"]
        and component.get("source_commit") == fencer["source_commit"],
        "PLATFORM_FENCER_ADMISSION_MISMATCH",
    )


def environment() -> dict[str, str]:
    names = {
        "PATH",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "DOCKER_CONFIG",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
    return {
        key: value
        for key, value in os.environ.items()
        if key in names or key.startswith("LC_")
    }


def verify_signatures(images: list[dict[str, Any]], cosign: Path) -> None:
    require(cosign.is_file(), "PLATFORM_COSIGN_REQUIRED")
    version = subprocess.run(
        [str(cosign), "version", "--json"],
        env=environment(),
        capture_output=True,
        timeout=15,
        check=False,
    )
    try:
        version_value = json.loads(version.stdout)
    except ValueError as error:
        raise PreflightError("PLATFORM_COSIGN_VERSION_INVALID") from error
    require(
        version.returncode == 0
        and isinstance(version_value, dict)
        and version_value.get("gitVersion") == "v3.1.4"
        and version_value.get("gitTreeState") == "clean",
        "PLATFORM_COSIGN_VERSION_INVALID",
    )
    for pin in images:
        result = subprocess.run(
            [
                str(cosign),
                "verify",
                "--certificate-identity",
                pin["signature_identity"],
                "--certificate-oidc-issuer",
                pin["oidc_issuer"],
                "--certificate-github-workflow-sha",
                pin["source_commit"],
                pin["image"],
            ],
            env=environment(),
            capture_output=True,
            timeout=60,
            check=False,
        )
        require(result.returncode == 0, "PLATFORM_IMAGE_SIGNATURE_INVALID")
        try:
            payloads = json.loads(result.stdout)
        except ValueError as error:
            raise PreflightError("PLATFORM_IMAGE_SIGNATURE_INVALID") from error
        require(
            isinstance(payloads, list)
            and bool(payloads)
            and all(
                isinstance(payload, dict)
                and isinstance(payload.get("critical"), dict)
                and isinstance(payload["critical"].get("image"), dict)
                and payload.get("critical", {})
                .get("image", {})
                .get("docker-manifest-digest")
                == pin["image"].split("@", 1)[1]
                for payload in payloads
            ),
            "PLATFORM_IMAGE_SIGNATURE_INVALID",
        )


def check_image_bindings(lock: dict[str, Any], inventory: dict[str, Any]) -> None:
    require(isinstance(inventory.get("instances"), list), "PLATFORM_INSTANCES_REQUIRED")
    for pin in lock["images"]:
        instances = [
            row
            for row in inventory["instances"]
            if isinstance(row, dict) and row.get("role") == pin["role"]
        ]
        require(bool(instances), "PLATFORM_LOCKED_ROLE_MISSING")
        require(
            all(
                row.get("image") == pin["image"] and "build" not in row
                for row in instances
            ),
            "PLATFORM_IMAGE_BINDING_MISMATCH",
        )


def preflight(
    lock_path: Path, sources_path: Path, inventory_path: Path, cosign: Path
) -> dict[str, Any]:
    lock, sources, inventory = (
        load_lock(lock_path),
        read(sources_path),
        read(inventory_path),
    )
    require(set(sources) == set(SOURCE_REPOSITORIES), "PLATFORM_SOURCE_SET_INVALID")
    verified_sources = {
        pin["id"]: verify_source(pin, sources[pin["id"]]) for pin in lock["sources"]
    }
    check_fencer_admission(lock, verified_sources["infrastructure"][1])
    roots = {name: verified[0] for name, verified in verified_sources.items()}
    opaque_roles = {
        catalog["product"] + "/" + role["id"]
        for catalog in (
            read(path / "deployment-catalog.json") for path in roots.values()
        )
        for role in catalog["roles"]
        if role["opaque"]
    }
    require(
        opaque_roles
        == {role for name, role in IMAGE_ROLES.items() if name != "postgresql-fencer"},
        "PLATFORM_OPAQUE_ROLE_SET_MISMATCH",
    )
    check_image_bindings(lock, inventory)
    inventory_bytes = canonical(inventory)
    with tempfile.TemporaryDirectory(prefix="drp-placement-") as directory:
        snapshot = Path(directory) / "inventory.json"
        snapshot.write_bytes(inventory_bytes)
        snapshot.chmod(0o600)
        command = [
            sys.executable,
            "-I",
            "-B",
            str(roots["infrastructure"] / "tools/placement.py"),
            "plan",
            "--inventory",
            str(snapshot),
        ]
        for name in SOURCE_REPOSITORIES:
            command += ["--catalog", str(roots[name] / "deployment-catalog.json")]
        result = subprocess.run(
            command,
            env=environment(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    try:
        placement = json.loads(result.stdout)
    except ValueError as error:
        raise PreflightError("PLATFORM_PLACEMENT_VALIDATOR_FAILED") from error
    if result.returncode:
        code = placement.get("code", "")
        raise PreflightError(
            code
            if re.fullmatch(r"PLACEMENT_[A-Z_]+", code)
            else "PLATFORM_PLACEMENT_VALIDATOR_FAILED"
        )
    require(
        placement.get("status") == "VALIDATED_INVENTORY"
        and placement.get("ready_to_start") is False,
        "PLATFORM_PLACEMENT_VALIDATOR_FAILED",
    )
    verify_signatures(lock["images"], cosign)
    return {
        "schema_version": 1,
        "status": "PLATFORM_PREFLIGHT_PASSED",
        "lock_sha256": hashlib.sha256(canonical(lock)).hexdigest(),
        "inventory_sha256": hashlib.sha256(inventory_bytes).hexdigest(),
        "repositories": 5,
        "source_artifacts_verified": len(roots),
        "source_releases_verified": sum(
            pin["archive_url"] is not None for pin in lock["sources"]
        ),
        "unpublished_candidate_sources": [
            pin["id"] for pin in lock["sources"] if pin["archive_url"] is None
        ],
        "image_signatures_verified": len(lock["images"]),
        "placement": placement,
        "ready_to_start": False,
        "owner_workflow_executed": False,
        "owner_configuration_verified": False,
        "owner_quality_admission_verified": False,
        "full_platform_e2e_verified": False,
        "physical_distribution_verified": False,
        "working_runtime_switched": False,
        "queue_resume_issued": False,
        "inference_requested": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lock", type=Path, default=ROOT / "dependencies/platform.lock.json"
    )
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--cosign", type=Path, required=True)
    args = parser.parse_args()
    try:
        require(sys.version_info[:2] == (3, 13), "PLATFORM_PYTHON_313_REQUIRED")
        result = preflight(args.lock, args.sources, args.inventory, args.cosign)
    except PreflightError as error:
        print(json.dumps({"status": "BLOCKED", "code": error.code}))
        return 2
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        zipfile.BadZipFile,
        subprocess.TimeoutExpired,
    ):
        print(
            json.dumps(
                {"status": "BLOCKED", "code": "PLATFORM_INPUT_OR_TRANSPORT_INVALID"}
            )
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
