"""Bind an existing renewal task through the provider's read-only interface."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import plistlib
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_egress as delivery
import asc_host_egress_package as packages
from asc_host_recovery import RecoveryOperator, publish, require


def projection(value: Any) -> dict[str, Any]:
    result = delivery.object_value(value)
    fields = {
        "owner",
        "schema_version",
        "code",
        "identity",
        "ca_sha256",
        "scope_sha256",
        "certificate_path",
        "ca_path",
        "status_path",
    }
    require(
        set(result) == fields,
        "ASC_INSTALL_EGRESS_DESCRIPTION_INVALID",
    )
    require(
        result.get("owner") == "public-egress-gateway"
        and type(result.get("schema_version")) is int
        and result["schema_version"] == 1
        and result.get("code") == "EGRESS_RENEWAL_BINDING_VERIFIED"
        and isinstance(result.get("identity"), str)
        and result["identity"].startswith("spiffe://")
        and all(
            isinstance(result[k], str) and re.fullmatch(r"[a-f0-9]{64}", result[k])
            for k in ("ca_sha256", "scope_sha256")
        ),
        "ASC_INSTALL_EGRESS_DESCRIPTION_INVALID",
    )
    for key, basename in (
        ("certificate_path", "client.crt"),
        ("ca_path", "ca.crt"),
        ("status_path", "status.json"),
    ):
        raw = result[key]
        require(
            isinstance(raw, str)
            and Path(raw).is_absolute()
            and Path(raw).name == basename
            and ".." not in Path(raw).parts
            and not any(c in raw for c in "\r\n\x00"),
            "ASC_INSTALL_EGRESS_DESCRIPTION_INVALID",
        )
    require(
        Path(result["certificate_path"]).parent == Path(result["ca_path"]).parent,
        "ASC_INSTALL_EGRESS_DESCRIPTION_INVALID",
    )
    return result


def describe(directory: Path, state: Path) -> dict[str, Any]:
    names: set[str] = packages.FILES | (
        {"release.json"} if (directory / "release.json").exists() else set()
    )
    before = {name: delivery.read(directory / name, 65536) for name in names}
    packages.entries(directory, before, complete=True)
    packages.verify(before)
    try:
        answer = subprocess.run(
            [
                sys.executable,
                "-B",
                str(directory / "renewal.py"),
                "describe",
                "--state-directory",
                str(state),
            ],
            capture_output=True,
            check=False,
            timeout=30,
            env=artifacts.child_environment(),
            cwd=directory,
        )
    except (subprocess.TimeoutExpired, OSError):
        raise ValueError("ASC_INSTALL_EGRESS_DESCRIPTION_UNCONFIRMED") from None
    require(
        all(
            delivery.read(directory / name, 65536) == data
            for name, data in before.items()
        ),
        "ASC_INSTALL_EGRESS_PACKAGE_CHANGED",
    )
    packages.entries(directory, before, complete=True)
    require(
        len(answer.stdout) <= 65536 and len(answer.stderr) <= 4096,
        "ASC_INSTALL_EGRESS_DESCRIPTION_INVALID",
    )
    if answer.returncode:
        code = "DESCRIPTION_UNCONFIRMED"
        try:
            diagnostic = json.loads(answer.stderr)
            if isinstance(diagnostic, dict):
                candidate = cast(dict[str, Any], diagnostic).get("code")
                if isinstance(candidate, str) and re.fullmatch(
                    r"[A-Z][A-Z0-9_]{1,72}", candidate
                ):
                    code = candidate
        except (ValueError, TypeError):
            pass
        raise ValueError("ASC_INSTALL_EGRESS_" + code)
    return projection(json.loads(answer.stdout))


def same_source(source: str, native: Path, system: str) -> bool:
    """Recognize only the documented Docker Desktop Windows drive mapping."""
    if system != "Windows":
        return PurePosixPath(source) == PurePosixPath(str(native))
    match = re.fullmatch(r"/run/desktop/mnt/host/([a-z])/(.+)", source)
    if match:
        source = match[1].upper() + ":/" + match[2]
    return PureWindowsPath(source) == PureWindowsPath(str(native))


def bindings(
    value: dict[str, Any], client: RecoveryOperator, installation: str
) -> None:
    require(
        set(value)
        == {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "identity",
            "ca_sha256",
            "project",
            "daemon_id",
            "image_id",
            "preparation_sha256",
            "configuration_sha256",
            "source_paths",
            "installation_ready",
            "queue_resumed",
        }
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("installation_id") == installation
        and value.get("code") == "ASC_INSTALL_EGRESS_BINDING_PREPARED"
        and value.get("project") == client.project
        and value.get("daemon_id") == client.daemon
        and value.get("installation_ready") is False
        and value.get("queue_resumed") is False
        and isinstance(value.get("image_id"), str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", value["image_id"]) is not None
        and isinstance(value.get("identity"), str)
        and value["identity"].startswith("spiffe://")
        and all(
            isinstance(value.get(k), str) and re.fullmatch(r"[a-f0-9]{64}", value[k])
            for k in ("ca_sha256", "preparation_sha256", "configuration_sha256")
        )
        and isinstance(value.get("source_paths"), dict)
        and set(value["source_paths"]) == {"egress", "egress-status"}
        and all(
            v is None or isinstance(v, str) for v in value["source_paths"].values()
        ),
        "ASC_INSTALL_EGRESS_BINDING_INVALID",
    )


def tasks(directory: Path) -> list[tuple[Path, bytes, dict[str, Any]]]:
    candidates = sorted(directory.glob("com.aelev.egress-renewal.*.plist"))
    require(len(candidates) <= 64, "ASC_INSTALL_EGRESS_TASK_AMBIGUOUS")
    result: list[tuple[Path, bytes, dict[str, Any]]] = []
    for path in candidates:
        artifacts.check_private(path)
        raw = delivery.read(path, 65536)
        try:
            value = plistlib.loads(raw)
            require(isinstance(value, dict), "ASC_INSTALL_EGRESS_TASK_INVALID")
            value = cast(dict[str, Any], value)
            args: Any = value.get("ProgramArguments")
            require(
                type(args) is list
                and len(args) == 5
                and all(isinstance(a, str) for a in args),
                "ASC_INSTALL_EGRESS_TASK_INVALID",
            )
            args = cast(list[str], args)
            require(
                args[2:4] == ["once", "--state-directory"]
                and Path(args[0]).is_absolute()
                and Path(args[4]).is_absolute()
                and Path(args[1]).name == "renewal.py"
                and Path(args[1]).parent.parent == Path(args[4])
                and re.fullmatch(r"runtime-[a-f0-9]{64}", Path(args[1]).parent.name)
                is not None
                and value.get("Label") == path.stem
                and path.stem
                == "com.aelev.egress-renewal."
                + hashlib.sha256(args[4].encode()).hexdigest()[:16],
                "ASC_INSTALL_EGRESS_TASK_INVALID",
            )
        except (ValueError, TypeError, KeyError, plistlib.InvalidFileException):
            raise ValueError("ASC_INSTALL_EGRESS_TASK_INVALID") from None
        result.append((path, raw, value))
    return result


def agents_directory() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def generation(root: Path, digest: str) -> dict[str, Any]:
    """Read an immutable generation, including one still used by the old task."""
    require(
        re.fullmatch(r"[a-f0-9]{64}", digest) is not None,
        "ASC_INSTALL_EGRESS_BINDING_CHANGED",
    )
    selected = root / ("generation-" + digest)
    artifacts.check_private(selected, directory=True)
    description = delivery.read(selected / "binding.json", 65536)
    require(
        hashlib.sha256(description).hexdigest() == digest,
        "ASC_INSTALL_EGRESS_BINDING_CHANGED",
    )
    result = delivery.object_value(json.loads(description))
    require(
        delivery.read(selected / "plan.json", 65536)
        == json.dumps(result["plan"], sort_keys=True).encode(),
        "ASC_INSTALL_EGRESS_BINDING_CHANGED",
    )
    packages.entries(
        selected,
        {
            "binding.json": description,
            "plan.json": json.dumps(result["plan"], sort_keys=True).encode(),
        },
        complete=True,
    )
    return result


def current(root: Path) -> tuple[bytes | None, dict[str, Any] | None]:
    path = root / "current.json"
    if not path.exists() and not path.is_symlink():
        return None, None
    raw = delivery.read(path, 8192)
    value = delivery.object_value(json.loads(raw))
    require(
        set(value) == {"generation"}
        and isinstance(value.get("generation"), str)
        and re.fullmatch(r"[a-f0-9]{64}", value["generation"]) is not None,
        "ASC_INSTALL_EGRESS_BINDING_CHANGED",
    )
    return raw, generation(root, value["generation"])


def select(root: Path, result: dict[str, Any], previous: bytes | None) -> None:
    """Keep each plan immutable and advance only the verified owner selector."""
    raw = json.dumps(result, sort_keys=True).encode()
    require(len(raw) <= 65536, "ASC_INSTALL_EGRESS_BINDING_TOO_LARGE")
    generation = hashlib.sha256(raw).hexdigest()
    pointer = json.dumps({"generation": generation}, sort_keys=True).encode()
    with artifacts.instance_lock(root, "egress-binding.lock"):
        actual, _ = current(root)
        require(actual in (previous, pointer), "ASC_INSTALL_EGRESS_BINDING_CHANGED")
        selected = root / ("generation-" + generation)
        if not selected.exists():
            selected.mkdir(mode=0o700)
            artifacts.private(selected, directory=True)
        artifacts.check_private(selected, directory=True)
        packages.entries(
            selected,
            {
                "binding.json": raw,
                "plan.json": json.dumps(result["plan"], sort_keys=True).encode(),
            },
            complete=False,
        )
        publish(
            selected / "plan.json", json.dumps(result["plan"], sort_keys=True).encode()
        )
        publish(selected / "binding.json", raw)
        packages.synchronize(selected)
        packages.synchronize(root)
        if actual != pointer:
            artifacts.save(root / "current.json", {"generation": generation})
            packages.synchronize(root)
        checked, _ = current(root)
        require(checked == pointer, "ASC_INSTALL_EGRESS_BINDING_CHANGED")


def prepare(
    value: dict[str, Any],
    client: RecoveryOperator,
    installation: str,
    provider_image: str,
) -> dict[str, Any]:
    """Automatically build the exact native plan; do not pause or replace a task."""
    bindings(value, client, installation)
    require(client.system == "Darwin", "ASC_INSTALL_EGRESS_LEGACY_TASK_OS_UNSUPPORTED")
    image, directory, _ = packages.acquire(client, installation, provider_image)
    from asc_host_egress_task import source_evidence

    owned = source_evidence(client, installation)
    candidates = (
        [owned]
        if owned is not None
        else [(p, raw, task, raw) for p, raw, task in tasks(agents_directory())]
    )
    selected: list[tuple[Path, bytes, dict[str, Any], dict[str, Any], bytes]] = []
    for path, raw, task, actual in candidates:
        try:
            public = describe(directory, Path(task["ProgramArguments"][4]))
        except ValueError as error:
            if str(error) == "ASC_INSTALL_EGRESS_CLIENT_APPROVAL_REQUIRED":
                continue
            raise
        if (
            public["identity"] == value["identity"]
            and public["ca_sha256"] == value["ca_sha256"]
        ):
            selected.append((path, raw, task, public, actual))
    require(len(selected) == 1, "ASC_INSTALL_EGRESS_TASK_AMBIGUOUS")
    path, raw, task, public, actual = selected[0]
    source = Path(public["certificate_path"]).parent
    status = Path(public["status_path"]).parent
    root = client.cache / ("egress-binding-" + installation)
    if not root.exists():
        root.mkdir(mode=0o700)
        artifacts.private(root, directory=True)
    artifacts.check_private(root, directory=True)
    owner = root / "owner.json"
    require(
        owner.exists() or not any(root.iterdir()),
        "ASC_INSTALL_EGRESS_BINDING_FOREIGN_STATE",
    )
    publish(
        owner,
        json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": installation,
                "project": client.project,
                "daemon_id": client.daemon,
            },
            sort_keys=True,
        ).encode(),
    )
    packages.synchronize(root)
    original_selector, previous = current(root)
    for role, native in (("egress", source), ("egress-status", status)):
        original = value["source_paths"][role]
        if original is None:
            require(
                isinstance(previous, dict),
                "ASC_INSTALL_EGRESS_PREVIOUS_BINDING_REQUIRED",
            )
            previous = cast(dict[str, Any], previous)
            previous_plan: dict[str, Any] = previous["plan"]
            delivery.validate(previous_plan, client)
            require(
                previous_plan["installation_id"] == installation
                and previous_plan["identity"] == value["identity"]
                and previous_plan["ca_sha256"] == value["ca_sha256"]
                and previous["scope_sha256"] == public["scope_sha256"],
                "ASC_INSTALL_EGRESS_BINDING_INVALID",
            )
            original = previous_plan[
                "client_directory" if role == "egress" else "status_directory"
            ]
        require(
            same_source(original, native, client.system),
            "ASC_INSTALL_EGRESS_SOURCE_MISMATCH",
        )
    require(
        hashlib.sha256(delivery.read(source / "ca.crt", 65536)).hexdigest()
        == value["ca_sha256"],
        "ASC_INSTALL_EGRESS_TRUST_CHANGED",
    )
    args = task["ProgramArguments"]
    original_provider = Path(args[1]).parent
    old_files = {
        name: delivery.read(original_provider / name, 65536)
        for name in packages.MODULES
    }
    release = hashlib.sha256(
        b"".join(name.encode() + old_files[name] for name in packages.MODULES)
    ).hexdigest()
    require(
        original_provider.name == "runtime-" + release,
        "ASC_INSTALL_EGRESS_PROVIDER_CHANGED",
    )
    plan = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "project": client.project,
        "daemon_id": client.daemon,
        "image_id": value["image_id"],
        "identity": value["identity"],
        "ca_sha256": value["ca_sha256"],
        "provider_python": args[0],
        "provider_directory": str(original_provider),
        "provider_modules": {
            name: hashlib.sha256(data).hexdigest() for name, data in old_files.items()
        },
        "provider_state": args[4],
        "client_directory": str(source),
        "status_directory": str(status),
    }
    delivery.validate(plan, client)
    require(delivery.read(path, 65536) == actual, "ASC_INSTALL_EGRESS_TASK_CHANGED")
    result = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "code": "ASC_INSTALL_EGRESS_NATIVE_BINDING_PREPARED",
        "binding": value,
        "provider_image_id": image,
        "scope_sha256": public["scope_sha256"],
        "source_task": {
            "path": str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "definition_base64": base64.b64encode(raw).decode(),
        },
        "plan": plan,
        "timer_changed": False,
        "installation_ready": False,
        "queue_resumed": False,
    }
    select(root, result, original_selector)
    return result


def main() -> None:
    from asc_host_control import ControlRecovery

    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "endpoint",
        "daemon-id",
        "project",
        "installation-id",
        "installer",
        "provider-image",
    ):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    try:
        artifacts.check_private(args.request)
        document = json.loads(delivery.read(args.request, 262144))
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=args.daemon_id,
            project=args.project,
            cache=args.cache,
        )
        actor = ControlRecovery(client, args.installation_id, args.installer)
        artifacts.owner_root(
            client.cache, read_only=(client.cache / "owner.json").exists()
        )
        with artifacts.instance_lock(client.cache, "control-installation.lock"):
            require(
                client.system == "Darwin",
                "ASC_INSTALL_EGRESS_LEGACY_TASK_OS_UNSUPPORTED",
            )
            packages.acquire(client, args.installation_id, args.provider_image)
            actor.ensure_operator()
            binding = actor.stage(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "action": "deployment-egress-prepare",
                    "deployment": document,
                }
            )
            result = prepare(binding, client, args.installation_id, args.provider_image)
        # The private receipt contains paths and the original task. The CLI
        # reports only the outcome, never copies it into general logs.
        sys.stdout.write(
            json.dumps(
                {
                    key: result[key]
                    for key in (
                        "owner",
                        "schema_version",
                        "installation_id",
                        "code",
                        "timer_changed",
                        "installation_ready",
                        "queue_resumed",
                    )
                }
            )
            + "\n"
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        code = str(error)
        if re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code) is None:
            code = "ASC_INSTALL_EGRESS_BINDING_UNCONFIRMED"
        sys.stderr.write(json.dumps({"code": code}) + "\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
