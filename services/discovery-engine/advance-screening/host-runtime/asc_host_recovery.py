"""Acquire and invoke the public operator; never implement another controller."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, cast

import asc_host_artifacts as artifacts

HERE = Path(__file__).resolve().parent
sys.path.insert(
    0, str(HERE / "src" if (HERE / "src").is_dir() else HERE.parent / "src")
)
from advance_screening.installation_scope import ROLES  # noqa: E402

LIMIT = 512 * 1024
FILES = {"recovery.py", "recovery_cli.py", "recovery_host.py", "recovery.sha256"}
SHA = r"sha256:[a-f0-9]{64}"
PIPES = {
    "npipe:////./pipe/docker_engine",
    "npipe:////./pipe/dockerDesktopLinuxEngine",
}
Runner = Callable[[Sequence[str], bytes | None, float | None], bytes]


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def execute(
    arguments: Sequence[str], payload: bytes | None, timeout: float | None
) -> bytes:
    """Only fixed argv; never inherit remote Docker contexts or host credentials."""
    result = subprocess.run(
        list(arguments),
        input=payload,
        capture_output=True,
        check=False,
        timeout=timeout,
        env=artifacts.child_environment(),
    )
    if result.returncode:
        code = "ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED"
        if (
            list(arguments[3:5]) == ["image", "inspect"]
            and len(result.stderr) <= 4096
            and b"No such image:" in result.stderr
        ):
            raise ValueError("ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND")
        try:
            value = json.loads(result.stderr)
            candidate = (
                cast(dict[str, Any], value).get("code")
                if isinstance(value, dict)
                else None
            )
            if isinstance(candidate, str) and re.fullmatch(
                r"(?:RECOVERY|ASC_INSTALL)_[A-Z0-9_]{1,96}", candidate
            ):
                code = candidate
        except (ValueError, TypeError):
            pass
        raise ValueError(code)
    require(len(result.stdout) <= 2 * 1024**2, "ASC_INSTALL_RECOVERY_OUTPUT_TOO_LARGE")
    return result.stdout


def scope(value: dict[str, Any], project: str, daemon: str) -> bytes:
    """Constrain even the public operator to this installation's nine roles."""
    require(
        set(value) == {"schema_version", "daemon_id", "action", "targets"}
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["daemon_id"] == daemon
        and value["action"] in {"status", "suspend", "replace"}
        and isinstance(value["targets"], list)
        and len(cast(list[Any], value["targets"])) == len(ROLES),
        "ASC_INSTALL_RECOVERY_SCOPE_INVALID",
    )
    names: set[str] = set()
    services: set[str] = set()
    for raw_row in cast(list[Any], value["targets"]):
        fields = {"name", "expected"}
        if value["action"] == "replace":
            fields |= {"previous_native_count", "replacement_image"}
        require(
            isinstance(raw_row, dict) and set(cast(dict[str, Any], raw_row)) == fields,
            "ASC_INSTALL_RECOVERY_SCOPE_INVALID",
        )
        row = cast(dict[str, Any], raw_row)
        expected = cast(dict[str, Any], row["expected"])
        require(
            isinstance(row["name"], str)
            and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,253}", row["name"]))
            and row["name"] not in names
            and isinstance(row["expected"], dict)
            and set(expected) == {"id", "image", "project", "service", "config_hash"}
            and all(isinstance(v, str) for v in expected.values()),
            "ASC_INSTALL_RECOVERY_SCOPE_INVALID",
        )
        require(
            expected["project"] == project
            and expected["service"] not in services
            and expected["service"] in {"advance-screening-" + r for r in ROLES}
            and bool(re.fullmatch(r"[a-f0-9]{64}", expected["id"]))
            and bool(re.fullmatch(SHA, expected["image"]))
            and bool(re.fullmatch(r"[a-f0-9]{64}", expected["config_hash"])),
            "ASC_INSTALL_RECOVERY_SCOPE_INVALID",
        )
        if value["action"] == "replace":
            require(
                type(row["previous_native_count"]) is int
                and row["previous_native_count"] >= 0
                and isinstance(row["replacement_image"], str)
                and bool(re.fullmatch(SHA, row["replacement_image"])),
                "ASC_INSTALL_RECOVERY_REPLACEMENT_INVALID",
            )
        names.add(row["name"])
        services.add(expected["service"])
    raw = json.dumps(value, sort_keys=True).encode()
    require(len(raw) <= LIMIT, "ASC_INSTALL_RECOVERY_REQUEST_TOO_LARGE")
    return raw


def archive(raw: bytes) -> dict[str, bytes]:
    """Do not extract paths, links, devices or code outside the pinned bundle."""
    require(0 < len(raw) <= 2 * 1024**2, "ASC_INSTALL_RECOVERY_BUNDLE_INVALID")
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as stream:
            for index, member in enumerate(stream):
                path = PurePosixPath(member.name)
                require(
                    index < 8 and not path.is_absolute() and ".." not in path.parts,
                    "ASC_INSTALL_RECOVERY_BUNDLE_INVALID",
                )
                if member.isdir() and str(path) == ".":
                    continue
                require(
                    member.isfile()
                    and str(path) in FILES
                    and str(path) not in files
                    and 0 < member.size <= LIMIT
                    and not member.mode & 0o022,
                    "ASC_INSTALL_RECOVERY_BUNDLE_INVALID",
                )
                body = stream.extractfile(member)
                require(body is not None, "ASC_INSTALL_RECOVERY_BUNDLE_INVALID")
                assert body is not None
                data = body.read(member.size + 1)
                require(len(data) == member.size, "ASC_INSTALL_RECOVERY_BUNDLE_INVALID")
                files[str(path)] = data
    except (tarfile.TarError, OSError):
        raise ValueError("ASC_INSTALL_RECOVERY_BUNDLE_INVALID") from None
    require(set(files) == FILES, "ASC_INSTALL_RECOVERY_BUNDLE_INVALID")
    require(
        files["recovery.sha256"].decode()
        == hashlib.sha256(files["recovery.py"]).hexdigest() + "  recovery.py\n",
        "ASC_INSTALL_RECOVERY_BUNDLE_DIGEST_INVALID",
    )
    return files


def publish(path: Path, data: bytes) -> None:
    """Reconcile only known interrupted bytes; retain partials without overwrite."""
    require(not path.is_symlink(), "ASC_INSTALL_RECOVERY_CACHE_INVALID")
    if path.exists():
        private(path)
        require(
            path.read_bytes() == data,
            "ASC_INSTALL_RECOVERY_CACHE_CHANGED",
        )
        return
    temporary = path.with_name(path.name + ".pending")
    if temporary.exists() or temporary.is_symlink():
        private(temporary)
        previous = temporary.read_bytes()
        require(data.startswith(previous), "ASC_INSTALL_RECOVERY_PARTIAL_CHANGED")
        if previous == data:
            os.replace(temporary, path)
            return
        require(
            len(list(path.parent.glob(path.name + ".partial-*"))) < 3,
            "ASC_INSTALL_RECOVERY_PARTIAL_BUDGET_EXHAUSTED",
        )
        preserved = path.with_name(
            path.name + ".partial-" + hashlib.sha256(previous).hexdigest()
        )
        require(
            not preserved.exists() and not preserved.is_symlink(),
            "ASC_INSTALL_RECOVERY_PARTIAL_PRESERVED",
        )
        os.rename(temporary, preserved)
    with temporary.open("xb") as stream:
        artifacts.private(temporary)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def private(path: Path, *, directory: bool = False) -> None:
    """Keep security errors bounded while preserving the existing ACL/mode."""
    try:
        artifacts.check_private(path, directory=directory)
    except ValueError:
        raise ValueError("ASC_INSTALL_RECOVERY_CACHE_INVALID") from None


def receipt(raw: bytes, request: dict[str, Any], daemon: str) -> dict[str, Any]:
    parsed: Any = json.loads(raw)
    require(isinstance(parsed, dict), "ASC_INSTALL_RECOVERY_RECEIPT_INVALID")
    result = cast(dict[str, Any], parsed)
    require(
        type(result.get("schema_version")) is int
        and result["schema_version"] == 1
        and result.get("daemon_id") == daemon
        and isinstance(result.get("targets"), dict)
        and set(result["targets"]) == {r["name"] for r in request["targets"]},
        "ASC_INSTALL_RECOVERY_RECEIPT_INVALID",
    )
    for row in request["targets"]:
        raw_target: Any = result["targets"][row["name"]]
        require(isinstance(raw_target, dict), "ASC_INSTALL_RECOVERY_RECEIPT_INVALID")
        target = cast(dict[str, Any], raw_target)
        require(
            isinstance(target.get("expected"), dict)
            and all(
                type(target.get(k)) is int and target[k] >= 0
                for k in ("attempts", "native_count", "policy_limit")
            )
            and type(target.get("blocked")) is bool
            and type(target.get("automatic_recovery", False)) is bool,
            "ASC_INSTALL_RECOVERY_RECEIPT_INVALID",
        )
        expected = cast(dict[str, Any], target["expected"])
        if request["action"] != "replace":
            require(expected == row["expected"], "ASC_INSTALL_RECOVERY_RECEIPT_INVALID")
        else:
            require(
                expected.get("project") == row["expected"]["project"]
                and expected.get("service") == row["expected"]["service"]
                and expected.get("image") == row["replacement_image"]
                and isinstance(expected.get("id"), str)
                and bool(re.fullmatch(r"[a-f0-9]{64}", expected["id"]))
                and expected["id"] != row["expected"]["id"],
                "ASC_INSTALL_RECOVERY_RECEIPT_INVALID",
            )
    return result


class RecoveryOperator:
    """Only owner-scoped requests reach the already released provider tools."""

    def __init__(
        self,
        *,
        endpoint: str,
        daemon_id: str,
        project: str,
        cache: Path,
        runner: Runner = execute,
        docker: str | None = None,
    ) -> None:
        self.system = platform.system()
        require(
            self.system in {"Darwin", "Linux", "Windows"},
            "ASC_INSTALL_RECOVERY_HOST_PROFILE_UNSUPPORTED",
        )
        require(
            (
                self.system != "Windows"
                and bool(re.fullmatch(r"unix:///[^,\r\n\x00]+", endpoint))
            )
            or (self.system == "Windows" and endpoint in PIPES),
            "ASC_INSTALL_RECOVERY_LOCAL_DOCKER_REQUIRED",
        )
        require(
            bool(re.fullmatch(r"[A-Za-z0-9:_.-]{1,128}", daemon_id))
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project)),
            "ASC_INSTALL_RECOVERY_SCOPE_INVALID",
        )
        self.endpoint, self.daemon, self.project = endpoint, daemon_id, project
        require(
            not any(p.is_symlink() or p.is_junction() for p in (cache, *cache.parents)),
            "ASC_INSTALL_RECOVERY_CACHE_INVALID",
        )
        self.cache, self.runner = cache, runner
        self.docker = docker or shutil.which("docker") or ""
        require(
            bool(self.docker) and Path(self.docker).is_absolute(),
            "ASC_INSTALL_RECOVERY_DOCKER_REQUIRED",
        )

    def command(self, *arguments: str, payload: bytes | None = None) -> bytes:
        return self.runner(
            [self.docker, "--host", self.endpoint, *arguments], payload, 120
        )

    def acquire(self, reference: str) -> tuple[str, Path]:
        require(
            bool(re.fullmatch(r"[^\s@]+@" + SHA, reference)),
            "ASC_INSTALL_RECOVERY_PINNED_IMAGE_REQUIRED",
        )
        require(
            self.command("info", "--format", "{{.ID}}").decode().strip() == self.daemon,
            "ASC_INSTALL_RECOVERY_DAEMON_CHANGED",
        )
        # A classic Engine config ID need not equal a registry manifest digest.
        # Only a confirmed missing image authorizes an immutable pull.
        try:
            raw_image = self.command(
                "image", "inspect", reference, "--format", "{{json .}}"
            )
        except ValueError as error:
            if str(error) != "ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND":
                raise
            self.command("pull", reference)
            raw_image = self.command(
                "image", "inspect", reference, "--format", "{{json .}}"
            )
        image = cast(dict[str, Any], json.loads(raw_image))
        identifier = image.get("Id")
        require(
            isinstance(identifier, str)
            and bool(re.fullmatch(SHA, identifier))
            and image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.recovery.operator")
            == "1",
            "ASC_INSTALL_RECOVERY_IMAGE_INVALID",
        )
        assert isinstance(identifier, str)
        if self.system != "Darwin":
            require(
                image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.recovery.host-interface")
                == "2",
                "ASC_INSTALL_RECOVERY_HOST_PROTOCOL_MISMATCH",
            )
        self.cache = artifacts.owner_root(
            self.cache, read_only=(self.cache / "owner.json").exists()
        )
        directory = self.cache / ("recovery-" + identifier.removeprefix("sha256:"))
        require(not directory.is_symlink(), "ASC_INSTALL_RECOVERY_CACHE_INVALID")
        if not directory.exists():
            directory.mkdir(mode=0o700)
            artifacts.private(directory, directory=True)
        private(directory, directory=True)
        with artifacts.instance_lock(self.cache, "recovery-acquisition.lock"):
            selected = {
                "owner": "advance-screening",
                "schema_version": 1,
                "image": identifier,
            }
            marker = directory / "release.json"
            if marker.exists():
                private(marker)
                receipt = json.loads(marker.read_bytes())
                require(
                    {k: receipt.get(k) for k in selected} == selected
                    and set(receipt.get("files", {})) == FILES,
                    "ASC_INSTALL_RECOVERY_CACHE_INVALID",
                )
                for name, expected in receipt["files"].items():
                    private(directory / name)
                    require(
                        artifacts.digest(directory / name) == expected,
                        "ASC_INSTALL_RECOVERY_CACHE_CHANGED",
                    )
                return identifier, directory
            name = (
                "asc-recovery-package-"
                + hashlib.sha256((str(self.cache) + identifier).encode()).hexdigest()[
                    :24
                ]
            )
            rows = (
                self.command(
                    "ps",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    "name=^/" + name + "$",
                    "--format",
                    "{{.ID}}",
                )
                .decode()
                .splitlines()
            )
            require(len(rows) <= 1, "ASC_INSTALL_RECOVERY_PACKAGE_AMBIGUOUS")
            if not rows:
                # No start, socket, secrets, mounts, network or provider journal.
                self.command(
                    "create",
                    "--name",
                    name,
                    "--label",
                    "io.aelev.owner=advance-screening",
                    "--label",
                    "io.aelev.role=recovery-package",
                    "--network",
                    "none",
                    "--read-only",
                    identifier,
                )
            details = cast(
                dict[str, Any],
                json.loads(
                    self.command("container", "inspect", name, "--format", "{{json .}}")
                ),
            )
            require(
                details.get("Image") == identifier
                and details.get("Name") == "/" + name
                and not details.get("Mounts")
                and details.get("State", {}).get("Status") == "created"
                and details.get("Config", {}).get("Labels", {}).get("io.aelev.owner")
                == "advance-screening"
                and details["Config"]["Labels"].get("io.aelev.role")
                == "recovery-package",
                "ASC_INSTALL_RECOVERY_PACKAGE_CHANGED",
            )
            files = archive(
                self.command("cp", details["Id"] + ":/opt/aelev-recovery/.", "-")
            )
            for filename, data in files.items():
                publish(directory / filename, data)
            artifacts.save(
                marker,
                {
                    **selected,
                    "files": {
                        k: hashlib.sha256(v).hexdigest() for k, v in files.items()
                    },
                },
            )
            # The stopped immutable packaging container is retained as provenance.
            return identifier, directory

    def register_compute(
        self,
        value: dict[str, Any],
        *,
        image: str,
        state: Path,
    ) -> dict[str, Any]:
        """Register only this station's one explicit compute container."""
        require(
            set(value) == {"schema_version", "daemon_id", "action", "targets"}
            and type(value.get("schema_version")) is int
            and value["schema_version"] == 1
            and value.get("daemon_id") == self.daemon
            and value.get("action") == "register"
            and isinstance(value.get("targets"), list)
            and len(value["targets"]) == 1,
            "ASC_INSTALL_RECOVERY_COMPUTE_SCOPE_INVALID",
        )
        raw_row: Any = value["targets"][0]
        require(
            isinstance(raw_row, dict),
            "ASC_INSTALL_RECOVERY_COMPUTE_SCOPE_INVALID",
        )
        row = cast(dict[str, Any], raw_row)
        require(
            set(row) == {"name", "expected"},
            "ASC_INSTALL_RECOVERY_COMPUTE_SCOPE_INVALID",
        )
        raw_expected: Any = row.get("expected")
        require(
            isinstance(raw_expected, dict), "ASC_INSTALL_RECOVERY_COMPUTE_SCOPE_INVALID"
        )
        expected = cast(dict[str, Any], raw_expected)
        require(
            set(expected) == {"id", "image", "project", "service", "config_hash"}
            and expected.get("project") == self.project
            and expected.get("service") == "advance-screening-compute-runtime"
            and isinstance(row.get("name"), str)
            and re.fullmatch(r"aelev_[a-z0-9_]{1,248}", row["name"]) is not None
            and isinstance(expected.get("id"), str)
            and re.fullmatch(r"[a-f0-9]{64}", expected["id"]) is not None
            and isinstance(expected.get("image"), str)
            and re.fullmatch(SHA, expected["image"]) is not None
            and isinstance(expected.get("config_hash"), str)
            and re.fullmatch(r"[a-f0-9]{64}", expected["config_hash"]) is not None,
            "ASC_INSTALL_RECOVERY_COMPUTE_SCOPE_INVALID",
        )
        identifier, directory = self.acquire(image)
        metadata = json.loads(
            self.command("image", "inspect", identifier, "--format", "{{json .}}")
        )
        require(
            metadata.get("Id") == identifier
            and metadata.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.recovery.registration")
            == "1",
            "ASC_INSTALL_RECOVERY_REGISTRATION_UNSUPPORTED",
        )
        raw = json.dumps(value, sort_keys=True).encode()
        require(len(raw) <= LIMIT, "ASC_INSTALL_RECOVERY_REQUEST_TOO_LARGE")
        answer = self.runner(
            [
                sys.executable,
                "-B",
                "-S",
                str(directory / "recovery_host.py"),
                "--state",
                str(state),
                "--image",
                identifier,
                "--endpoint",
                self.endpoint,
            ],
            raw,
            None,
        )
        checked = receipt(answer, value, self.daemon)
        registered = checked["targets"][row["name"]]
        require(
            registered.get("registration_complete") is True
            and registered.get("automatic_recovery") is True
            and registered["policy_limit"] == 0
            and isinstance(checked.get("timer"), dict)
            and type(checked["timer"].get("active")) is bool,
            "ASC_INSTALL_RECOVERY_REGISTRATION_UNCONFIRMED",
        )
        return checked

    def run(self, value: dict[str, Any], *, image: str, state: Path) -> dict[str, Any]:
        raw = scope(value, self.project, self.daemon)
        require(
            not any(p.is_symlink() or p.is_junction() for p in (state, *state.parents))
            and state.is_dir()
            and (self.system != "Darwin" or "," not in str(state)),
            "ASC_INSTALL_RECOVERY_PRIVATE_STATE_REQUIRED",
        )
        try:
            artifacts.check_private(state, directory=True)
        except ValueError:
            raise ValueError("ASC_INSTALL_RECOVERY_PRIVATE_STATE_REQUIRED") from None
        state = state.resolve(strict=True)
        identifier, directory = self.acquire(image)
        if value["action"] == "status" and self.system == "Darwin":
            # Use the provider's read-only container entrypoint, not private imports.
            group = (
                self.command(
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--memory",
                    "32m",
                    "--pids-limit",
                    "16",
                    "--mount",
                    "type=bind,src="
                    + self.endpoint.removeprefix("unix://")
                    + ",dst=/var/run/docker.sock,readonly",
                    "--entrypoint",
                    "python",
                    identifier,
                    "-S",
                    "-c",
                    "import os;print(os.stat('/var/run/docker.sock').st_gid)",
                )
                .decode()
                .strip()
            )
            require(
                bool(re.fullmatch(r"[0-9]{1,10}", group)) and int(group) < 2**31,
                "ASC_INSTALL_RECOVERY_SOCKET_GROUP_INVALID",
            )
            answer = self.command(
                "run",
                "--rm",
                "--interactive",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--user",
                str(os.getuid()) + ":" + str(os.getgid()),
                "--group-add",
                group,
                "--memory",
                "128m",
                "--pids-limit",
                "32",
                "--mount",
                "type=bind,src=" + str(state) + ",dst=/var/lib/aelev-recovery,readonly",
                "--mount",
                "type=bind,src="
                + self.endpoint.removeprefix("unix://")
                + ",dst=/var/run/docker.sock,readonly",
                identifier,
                payload=raw + b"\n",
            )
        else:
            # The provider owns timer suspension, durable phases, reconciliation
            # and resume. No outer timeout may kill its live maintenance window.
            answer = self.runner(
                [
                    sys.executable,
                    "-B",
                    "-S",
                    str(directory / "recovery_host.py"),
                    "--state",
                    str(state),
                    "--image",
                    identifier,
                ],
                raw,
                None,
            )
        return receipt(answer, value, self.daemon)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("image", "endpoint", "daemon-id", "project"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.readline(LIMIT + 1)
        require(len(raw) <= LIMIT, "ASC_INSTALL_RECOVERY_REQUEST_TOO_LARGE")
        value = json.loads(raw)
        require(isinstance(value, dict), "ASC_INSTALL_RECOVERY_SCOPE_INVALID")
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=args.daemon_id,
            project=args.project,
            cache=args.cache,
        )
        result = client.run(value, image=args.image, state=args.state)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.TimeoutExpired,
    ) as error:
        code = str(error)
        if (
            re.fullmatch(r"(?:ASC_INSTALL_RECOVERY_|RECOVERY_)[A-Z0-9_]{1,96}", code)
            is None
        ):
            code = "ASC_INSTALL_RECOVERY_UNCONFIRMED"
        sys.stderr.write(json.dumps({"code": code}) + "\n")
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
