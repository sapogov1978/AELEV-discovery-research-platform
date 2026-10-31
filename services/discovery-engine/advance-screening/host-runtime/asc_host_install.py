"""Unattended owner-local installation after the native OS starts this script."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_client_export as client_export
import asc_host_hardware as hardware
import asc_host_services as services

HERE = Path(__file__).resolve().parent
SERVICE = HERE.parent


def retained_adapter(
    root: Path, previous: dict[str, Any], current: dict[str, Any]
) -> dict[str, str]:
    """An installer update must not silently drop an admitted serving adapter."""
    if not previous.get("adapter"):
        return {}
    path = Path(previous["adapter"])
    if (
        previous.get("model_digest") != current["model_digest"]
        or previous.get("binary_digest") != current["binary_digest"]
        or not path.resolve().is_relative_to(
            (root.parent / "training-runtime/exports").resolve()
        )
        or artifacts.digest(path) != previous.get("adapter_digest")
    ):
        raise ValueError("ASC_SELECTED_ADAPTER_REVALIDATION_REQUIRED")
    return {"adapter": str(path), "adapter_digest": previous["adapter_digest"]}


def event(name: str, **fields: Any) -> None:
    sys.stdout.write(json.dumps({"event": name, **fields}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def docker_context() -> str:
    override = os.environ.get("DOCKER_HOST", "")
    if override and not override.startswith(("unix://", "npipe://")):
        raise ValueError("REMOTE_DOCKER_HOST_FORBIDDEN")
    context = hardware.output(["docker", "context", "show"])
    endpoint = json.loads(hardware.output(["docker", "context", "inspect", context]))[
        0
    ]["Endpoints"]["docker"]["Host"]
    if not endpoint.startswith(("unix://", "npipe://")):
        raise ValueError("REMOTE_DOCKER_CONTEXT_FORBIDDEN")
    info = json.loads(
        hardware.output(
            ["docker", "--context", context, "info", "--format", "{{json .}}"]
        )
    )
    if info.get("OSType") != "linux":
        raise ValueError("LINUX_DOCKER_ENGINE_REQUIRED")
    return str(context)


def cmake_flags(backend: str) -> list[str]:
    if backend not in {"metal", "cuda", "cpu"}:
        raise ValueError("BACKEND_INVALID")
    flags = [
        "-DCMAKE_BUILD_TYPE=Release",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DGGML_NATIVE=ON",
        "-DGGML_OPENMP=OFF",
        "-DLLAMA_BUILD_TESTS=OFF",
        "-DLLAMA_BUILD_EXAMPLES=OFF",
        "-DLLAMA_BUILD_SERVER=ON",
        "-DLLAMA_OPENSSL=OFF",
        "-DLLAMA_BUILD_UI=OFF",
        "-DLLAMA_USE_PREBUILT_UI=OFF",
        "-DGGML_METAL=" + ("ON" if backend == "metal" else "OFF"),
        "-DGGML_METAL_EMBED_LIBRARY=ON",
        "-DGGML_CUDA=" + ("ON" if backend == "cuda" else "OFF"),
    ]
    if backend == "cuda":
        flags.append("-DCMAKE_CUDA_ARCHITECTURES=native")
    return flags


def ensure_tools(host: dict[str, Any], backend: str) -> str:
    cmake = shutil.which("cmake")
    if not cmake and host["system"] == "Darwin":
        brew = shutil.which("brew")
        if not brew:
            raise ValueError("APPROVED_HOMEBREW_REQUIRED")
        environment = artifacts.child_environment()
        environment.update(
            HOMEBREW_NO_AUTO_UPDATE="1",
            HOMEBREW_NO_ANALYTICS="1",
            HOMEBREW_NO_INSTALL_CLEANUP="1",
        )
        subprocess.run([brew, "install", "cmake"], check=True, env=environment)
        cmake = shutil.which("cmake")
    if not cmake and host["system"] == "Windows" and shutil.which("winget"):
        subprocess.run(
            [
                "winget",
                "install",
                "--id",
                "Kitware.CMake",
                "--exact",
                "--scope",
                "user",
                "--silent",
                "--disable-interactivity",
            ],
            check=True,
        )
        cmake = shutil.which("cmake")
        # WinGet does not update the environment of this already-running shell.
        if not cmake and os.environ.get("LOCALAPPDATA"):
            local = Path(os.environ["LOCALAPPDATA"])
            candidates = [
                local / "Programs/CMake/bin/cmake.exe",
                local / "Microsoft/WinGet/Links/cmake.exe",
            ]
            cmake = next((str(path) for path in candidates if path.is_file()), None)
    if not cmake:
        raise ValueError("APPROVED_CMAKE_REQUIRED")
    if host["system"] == "Darwin":
        hardware.output(["xcrun", "--find", "clang"])
    if backend == "cuda" and not shutil.which("nvcc"):
        raise ValueError(
            "APPROVED_CUDA_TOOLKIT_REQUIRED_DRIVERS_NOT_INSTALLED_BY_BOOTSTRAP"
        )
    return cmake


def verify_bundle(bundle: Path) -> str:
    path = bundle / "package.json"
    manifest = json.loads(path.read_text())
    if manifest["owner"] != "advance-screening" or manifest["schema_version"] != 1:
        raise ValueError("HOST_PACKAGE_OWNER_INVALID")
    for name, expected in manifest["files"].items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("HOST_PACKAGE_PATH_INVALID")
        if artifacts.digest(bundle / relative) != expected:
            raise ValueError("HOST_PACKAGE_DIGEST_MISMATCH")
    return artifacts.digest(path)


def package(root: Path, context: str) -> tuple[Path, dict[str, Any]]:
    model_lock = json.loads((SERVICE / "model-lock.json").read_text())
    source = json.loads((HERE / "source-lock.json").read_text())
    directory = root / "bundles"
    directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".export-", dir=directory) as temporary:
        subprocess.run(
            [
                "docker",
                "--context",
                context,
                "build",
                "--file",
                str(HERE / "Dockerfile"),
                "--target",
                "host-package",
                "--build-arg",
                "AELEV_ASC_HOST_ENGINE_REVISION=" + model_lock["llama_cpp_revision"],
                "--build-arg",
                "AELEV_ASC_HOST_ENGINE_SHA256=" + source["llama_cpp_source_sha256"],
                "--output",
                "type=local,dest=" + temporary,
                str(SERVICE),
            ],
            check=True,
        )
        identity = verify_bundle(Path(temporary))
        destination = directory / identity
        if destination.exists():
            if verify_bundle(destination) != identity:
                raise ValueError("INSTALLED_PACKAGE_CHANGED")
        else:
            Path(temporary).rename(destination)
    return destination, model_lock


def reusable_engine(
    root: Path, lock: dict[str, Any], host: dict[str, Any], selection: dict[str, Any]
) -> dict[str, Any] | None:
    """Reuse verified native code when only the installer package changed."""
    current = root / "config.json"
    if not current.exists():
        return None
    previous = json.loads(current.read_text())
    binary = Path(previous["binary"])
    if not binary.resolve().is_relative_to(root / "releases"):
        raise ValueError("ENGINE_PATH_OUTSIDE_INSTALLATION")
    if artifacts.digest(binary) != previous["binary_digest"]:
        raise ValueError("INSTALLED_ENGINE_CHANGED")

    def stable_host(value: dict[str, Any]) -> tuple[Any, ...]:
        return (
            value["system"],
            value["architecture"],
            value["cpu_count"],
            [gpu["name"] for gpu in value["gpus"]],
        )

    if host["system"] != "Darwin" or stable_host(host) != stable_host(previous["host"]):
        return None
    if selection != previous["selection"]:
        return None
    old_bundle = Path(previous["bundle"])
    if verify_bundle(old_bundle) != old_bundle.name:
        raise ValueError("INSTALLED_PACKAGE_CHANGED")
    old_lock = json.loads((old_bundle / "model-lock.json").read_text())
    if old_lock["llama_cpp_revision"] != lock["llama_cpp_revision"]:
        return None
    if json.loads((old_bundle / "source-lock.json").read_text()) != json.loads(
        (HERE / "source-lock.json").read_text()
    ):
        return None
    # CMake's persisted typed values are the actual flags, not a second promise.
    build = binary.parent.parent
    cache = (build / "CMakeCache.txt").read_text()
    import re

    for flag in cmake_flags(selection["backend"]):
        name, expected = flag[2:].split("=", 1)
        if not re.search(
            r"^" + re.escape(name) + r":[^=]+=\s*" + re.escape(expected) + r"$",
            cache,
            re.MULTILINE,
        ):
            return None
    manifest: dict[str, Any] = json.loads((build.parent / "manifest.json").read_text())
    if manifest.get("binary_digest") != previous["binary_digest"]:
        raise ValueError("INSTALLED_ENGINE_MANIFEST_CHANGED")
    # A build manifest is historical provenance and may retain the old root
    # after an owner-approved move. Only the verified live configuration owns
    # the current path; do not rewrite history or follow its stale location.
    return {**manifest, "binary": str(binary)}


def install(
    args: argparse.Namespace, *, compute_scope: tuple[str, str, str] | None = None
) -> None:
    import asc_host_installation_state as installation_state
    import asc_host_learning

    if asc_host_learning.pending(args.root) is not None:
        raise ValueError("ASC_TRAINING_ACTIVE_UPDATE_BLOCKED")
    host = hardware.inspect()
    selection = hardware.select_backend(host, args.backend)
    context = docker_context()
    cmake = ensure_tools(host, selection["backend"])
    root = artifacts.owner_root(args.root)
    source = installation_state.current(root)
    if source is not None:
        # A missing existing key is not a request to rotate the identity.
        artifacts.read_private(root / "api.key", 4096)
    bundle, lock = package(root, context)
    reused = reusable_engine(root, lock, host, selection)
    identity = hashlib.sha256(
        json.dumps(
            {
                "bundle": bundle.name,
                "host": {key: host[key] for key in ("system", "architecture")},
                "selection": selection,
                "gpu_names": [gpu["name"] for gpu in host["gpus"]],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    release = root / "releases" / identity
    release.mkdir(parents=True, exist_ok=True)
    stamp = release / "manifest.json"
    if reused is not None:
        manifest = reused
        binary = Path(manifest["binary"])
    elif stamp.exists():
        manifest = json.loads(stamp.read_text())
        binary = Path(manifest["binary"])
        if artifacts.digest(binary) != manifest["binary_digest"]:
            raise ValueError("INSTALLED_ENGINE_CHANGED")
    else:
        build = release / "build"
        environment = artifacts.child_environment()
        # The exported source has no .git. Do not report the parent AELEV commit
        # as the engine revision; archive and binary digests are authoritative.
        environment["GIT_CEILING_DIRECTORIES"] = str(bundle)
        if selection["backend"] == "cuda":
            environment["CUDA_VISIBLE_DEVICES"] = ",".join(selection["devices"])
        with (release / "build.log").open("a", encoding="utf-8") as log:
            subprocess.run(
                [
                    cmake,
                    "-S",
                    str(bundle / "engine"),
                    "-B",
                    str(build),
                    *cmake_flags(selection["backend"]),
                ],
                check=True,
                env=environment,
                stdout=log,
                stderr=log,
            )
            subprocess.run(
                [
                    cmake,
                    "--build",
                    str(build),
                    "--config",
                    "Release",
                    "--target",
                    "llama-server",
                    "--parallel",
                    "2",
                ],
                check=True,
                env=environment,
                stdout=log,
                stderr=log,
            )
        candidates = [
            build / "bin/llama-server",
            build / "bin/Release/llama-server.exe",
            build / "bin/llama-server.exe",
        ]
        candidate = next((path for path in candidates if path.is_file()), None)
        if candidate is None:
            raise ValueError("BUILT_SERVER_NOT_FOUND")
        binary = candidate
        version_result = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        version = version_result.stdout + version_result.stderr
        help_result = subprocess.run(
            [str(binary), "--help"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        help_text = help_result.stdout + help_result.stderr
        for flag in (
            "--api-key-file",
            "--no-context-shift",
            "--reasoning-budget",
            "--no-webui",
        ):
            if flag not in help_text:
                raise ValueError("ENGINE_REQUIRED_OPTION_MISSING")
        manifest = {
            "owner": "advance-screening",
            "binary": str(binary),
            "binary_digest": artifacts.digest(binary),
            "engine_revision": lock["llama_cpp_revision"],
            "bundle": bundle.name,
            "version_output": version,
            "backend": selection["backend"],
            "cmake": hardware.output([cmake, "--version"]),
        }
        artifacts.save(stamp, manifest)
    model = lock["models"][0]
    existing_weights = SERVICE / "models/qwen3-8b/weights"
    default_weights = (
        existing_weights
        if (existing_weights / model["file"]).exists()
        else root / "weights"
    )
    model_path = artifacts.fetch_model(model, args.model_directory or default_weights)
    key = artifacts.api_key(root)
    socket_directory = None
    if host["system"] == "Linux":
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime:
            raise ValueError("SYSTEMD_USER_SESSION_REQUIRED")
        socket_directory = str(
            Path(runtime)
            / ("aelev-asc-" + hashlib.sha256(str(root).encode()).hexdigest()[:12])
        )
    config = {
        "owner": "advance-screening",
        "schema_version": 1,
        "host": host,
        "selection": selection,
        "binary": str(binary),
        "binary_digest": manifest["binary_digest"],
        "bundle": str(bundle),
        "python": sys.executable,
        "model": str(model_path),
        "model_identity": model,
        "model_digest": model["sha256"],
        "api_key": str(key),
        "port": args.port,
        "threads": args.threads,
        "memory_gib": args.memory_gib,
        "socket_directory": socket_directory,
        "docker_context": context,
        "client_directory": str(args.client_directory.resolve()),
        "client_group": os.getgid() if os.name != "nt" else None,
    }
    if source is not None:
        old = json.loads(source)
        config.update(retained_adapter(root, old, config))
        if old.get("native_compute"):
            from asc_host_native_bridge import Client

            config["native_compute"] = True
            Client(root, config, str(uuid.uuid4()))  # Never detach on reinstall.
    invitation_path = getattr(args, "invitation", None)
    invitation = None
    compute_request = getattr(args, "compute_request", None)
    if compute_request is not None:
        if invitation_path is not None:
            raise ValueError("ASC_INSTALL_COMPUTE_REQUEST_INVALID")
        import asc_host_compute

        invitation = asc_host_compute.prepare(
            root, config, compute_request, expected_scope=compute_scope
        )
        config["native_compute"] = True
    if invitation_path is not None:
        invitation = artifacts.read_private(invitation_path, 65536)
        config["native_compute"] = True
    operation = installation_state.prepare(
        root, config, source=source, verify_package=verify_bundle, native=invitation
    )
    if getattr(args, "prepare_only", False):
        event(
            "host_runtime_prepared",
            root=str(root),
            generation=operation.name,
            applied=False,
            processing_enabled=False,
        )
        return
    apply_prepared(root, no_start=args.no_start)


def apply_prepared(root: Path, *, no_start: bool, quiet: bool = False) -> None:
    """Apply the frozen generation; caller holds the owner's installation lock."""
    import asc_host_installation_state as installation_state
    import asc_host_learning

    root = artifacts.owner_root(root, read_only=True)
    operation = installation_state.selected(root)
    if operation is None:
        raise ValueError("ASC_NATIVE_PREPARED_INSTALLATION_REQUIRED")
    _, _, target = installation_state.load(operation, root)
    candidate = installation_state.object_value(json.loads(target))

    def require_idle() -> None:
        if asc_host_learning.pending(root) is not None:
            raise ValueError("ASC_TRAINING_ACTIVE_UPDATE_BLOCKED")

    def exports(value: dict[str, Any]) -> None:
        artifacts.save(
            root / "connection.json",
            {
                "owner": "advance-screening",
                "transport": (
                    "unix" if value["socket_directory"] else "desktop-loopback"
                ),
                "host": "host.docker.internal",
                "port": value["port"],
                "model_digest": value["model_digest"],
                "backend": value["selection"]["backend"],
            },
        )
        client_export.prepare(value, root)
        asc_host_learning.prepare(value, root)

    config = installation_state.apply(
        root,
        operation,
        require_stopped=lambda: services.require_stopped(candidate, root),
        require_idle=require_idle,
        exports=exports,
        verify_package=verify_bundle,
    )
    if not quiet:
        event(
            "host_runtime_installed",
            root=str(root),
            host=config["host"],
            selection=config["selection"],
            processing_enabled=False,
        )
    if not no_start:
        services.start(config, root)
        event(
            "user_service_started", model_readiness="PENDING", processing_enabled=False
        )


def status(root: Path) -> dict[str, Any]:
    path = root / "status.json"
    if not path.exists():
        return {"state": "NOT_STARTED", "processing_enabled": False}
    result = json.loads(path.read_text())
    if (
        result["state"] != "STOPPED"
        and (
            datetime.now(UTC) - datetime.fromisoformat(result["updated_at"])
        ).total_seconds()
        > 10
    ):
        result["state"] = "UNKNOWN"
        result["reason"] = "SUPERVISOR_HEARTBEAT_STALE"
    return dict(result)


def connect_compute(root: Path, source: Path) -> dict[str, Any]:
    """Bind an already stopped, verified native release without manual edits."""
    import asc_host_installation_state as installation_state

    root = artifacts.owner_root(root, read_only=True)
    invitation = artifacts.read_private(source, 65536)
    with artifacts.instance_lock(root, "install.lock"):
        before = installation_state.current(root)
        if before is None:
            raise ValueError("ASC_NATIVE_PREPARED_INSTALLATION_REQUIRED")
        config = installation_state.object_value(json.loads(before))
        candidate = {**config, "native_compute": True}
        installation_state.prepare(
            root,
            candidate,
            source=before,
            verify_package=verify_bundle,
            native=invitation,
        )
        apply_prepared(root, no_start=True, quiet=True)
        return candidate


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "doctor",
            "install",
            "status",
            "start",
            "stop",
            "probe",
            "connect-compute",
            "apply-prepared",
        ],
    )
    parser.add_argument("--root", type=Path, default=SERVICE / "models/host-runtime")
    parser.add_argument("--model-directory", type=Path)
    parser.add_argument(
        "--client-directory", type=Path, default=SERVICE / "secrets/qwen"
    )
    parser.add_argument(
        "--backend", choices=["auto", "metal", "cuda", "cpu"], default="auto"
    )
    parser.add_argument("--port", type=int, default=18189)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--memory-gib", type=int, default=8)
    parser.add_argument("--no-start", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--invitation", type=Path)
    parser.add_argument("--compute-request", type=Path)
    args = parser.parse_args()
    if args.prepare_only and args.action != "install":
        raise ValueError("ASC_NATIVE_PREPARE_ONLY_REQUIRES_INSTALL")
    if args.compute_request is not None and (
        args.action != "install" or args.invitation is not None
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_REQUEST_INVALID")
    if sys.version_info[:2] != (3, 13):
        raise ValueError("NATIVE_PYTHON_313_REQUIRED")
    if (
        not 1024 <= args.port <= 65535
        or not 1 <= args.threads <= 64
        or not 6 <= args.memory_gib <= 64
    ):
        raise ValueError("RESOURCE_ARGUMENT_INVALID")
    if args.action == "doctor":
        host = hardware.inspect()
        event(
            "host_plan",
            host=host,
            selection=hardware.select_backend(host, args.backend),
            docker_context=docker_context(),
        )
    elif args.action == "install":
        root = artifacts.owner_root(args.root)
        args.root = root
        with artifacts.instance_lock(root, "install.lock"):
            install(args)
    elif args.action == "connect-compute":
        if args.invitation is None:
            raise ValueError("ASC_NATIVE_INVITATION_REQUIRED")
        config = connect_compute(args.root, args.invitation)
        if not args.no_start:
            services.start(config, args.root.resolve(strict=True))
        event("native_compute_connected", processing_enabled=False)
    elif args.action == "apply-prepared":
        root = artifacts.owner_root(args.root, read_only=True)
        with artifacts.instance_lock(root, "install.lock"):
            apply_prepared(root, no_start=args.no_start)
    else:
        root = args.root.resolve(strict=True)
        config = json.loads((root / "config.json").read_text())
        if config.get("owner") != "advance-screening":
            raise ValueError("INSTALL_OWNER_MISMATCH")
        if args.action == "status":
            event("host_status", **status(root))
        elif args.action == "start":
            with artifacts.instance_lock(root, "install.lock"):
                services.start(
                    json.loads(artifacts.read_private(root / "config.json")), root
                )
        elif args.action == "stop":
            with artifacts.instance_lock(root, "install.lock"):
                services.stop(config, root)
        elif args.action == "probe":
            mounts = [
                "--mount",
                f"type=bind,source={root / 'connection.json'},"
                "target=/connection.json,readonly",
                "--mount",
                f"type=bind,source={root / 'api.key'},target=/api.key,readonly",
            ]
            if config["socket_directory"]:
                mounts += [
                    "--mount",
                    f"type=bind,source={config['socket_directory']},target=/socket,readonly",
                ]
            if sys.platform != "win32":
                mounts += ["--user", f"{os.getuid()}:{os.getgid()}"]
            image = "aelev/advance-screening:host-client"
            subprocess.run(
                [
                    "docker",
                    "--context",
                    config["docker_context"],
                    "build",
                    "--file",
                    str(HERE / "Dockerfile"),
                    "--target",
                    "client",
                    "--tag",
                    image,
                    str(SERVICE),
                ],
                check=True,
            )
            subprocess.run(
                [
                    "docker",
                    "--context",
                    config["docker_context"],
                    "run",
                    "--rm",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges:true",
                    "--memory=64m",
                    "--cpus=0.2",
                    *mounts,
                    image,
                ],
                check=True,
            )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        # Command stdout/stderr and settings may contain credentials. Report only
        # our own fixed reason identifiers, never a subprocess command or body.
        reason = (
            str(error)
            if isinstance(error, ValueError | RuntimeError)
            else type(error).__name__
        )
        event("host_setup_failed", reason=reason)
        sys.exit(1)
