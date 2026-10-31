"""Real public artifact and operator against isolated enrollment and task files."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from installation_egress_delivery_sandbox import credentials

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host-runtime"))
import asc_host_egress as delivery  # noqa: E402
import asc_host_egress_binding as binding  # noqa: E402
import asc_host_egress_cycle as cycle  # noqa: E402
import asc_host_egress_task as task  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

from advance_screening.installation_docker import Docker  # noqa: E402
from advance_screening.installation_egress_delivery import bundle  # noqa: E402
from advance_screening.json_codec import encode  # noqa: E402


def snapshot(root: Path) -> dict[str, tuple[str, int, int]]:
    return {
        str(p.relative_to(root)): (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mode,
            p.stat().st_mtime_ns,
        )
        for p in root.rglob("*")
        if p.is_file()
    }


@contextlib.contextmanager
def fixture_directory(prefix: str, preserve_on_failure: bool) -> Generator[str]:
    temporary = tempfile.TemporaryDirectory(
        prefix=prefix, delete=not preserve_on_failure
    )
    with temporary as directory:
        try:
            yield directory
        except BaseException:
            # Preserve the private fixture if a native task cannot be observed
            # terminal. Never remove the files of an unconfirmed live process.
            raise
        else:
            if preserve_on_failure:
                temporary.cleanup()


def exercise_task(path: Path, definition: Path, client: RecoveryOperator) -> None:
    """Register and transfer only this temporary fixture's original timer."""
    launchd = task.Launchd()
    original = definition.read_bytes()
    metadata = task.definition(original)
    label = metadata["Label"]
    try:
        launchd.change("bootstrap", label, definition)
        with patch.object(binding, "agents_directory", return_value=definition.parent):
            operation = task.prepare(path, client, launchd)
        deadline = time.monotonic() + 90
        while not task.hold(operation, client, launchd)["timer_held"]:
            assert time.monotonic() < deadline, "FIXTURE_DRAIN_NOT_CONFIRMED"
            time.sleep(0.25)
        assert definition.read_bytes() == original
        activated_at = time.time()
        assert task.activate(operation, client, launchd)["timer_active"]
        report = (
            client.cache / ("egress-cycle-" + client_installation(path)) / "status.json"
        )
        deadline = time.monotonic() + 90
        while True:
            current = json.loads(delivery.read(report, 8192))
            if (
                current.get("checked_at", 0) >= activated_at
                and current.get("phase") == "COMPLETE"
            ):
                break
            assert time.monotonic() < deadline, "FIXTURE_NATIVE_CYCLE_NOT_CONFIRMED"
            time.sleep(0.25)
        assert task.confirm(operation, client, launchd)["timer_active"]
        assert task.ready(operation, client, launchd, wait_seconds=0)[
            "egress_cycle_verified"
        ]
        with patch.object(binding, "agents_directory", return_value=definition.parent):
            assert task.prepare(path, client, launchd) == operation
            native, _ = cycle.load(path, client)
            assert (
                binding.prepare(
                    native["binding"],
                    client,
                    native["installation_id"],
                    native["provider_image_id"],
                )
                == native
            )
        target = task.definition(definition.read_bytes())
        assert {k: v for k, v in target.items() if k != "ProgramArguments"} == {
            k: v for k, v in metadata.items() if k != "ProgramArguments"
        }
        assert (operation / "source.plist").read_bytes() == original
    finally:
        current = task.definition(definition.read_bytes())
        observed = launchd.observe(label, definition, current)
        if observed["registered"]:
            launchd.change("disable", label, definition)
            deadline = time.monotonic() + 90
            while not launchd.observe(label, definition, current)["idle"]:
                assert time.monotonic() < deadline, "FIXTURE_TASK_FILES_PRESERVED"
                time.sleep(0.25)
            launchd.change("bootout", label, definition)
        assert not launchd.observe(label, definition, current)["registered"]
        launchd.change("enable", label, definition)


def client_installation(path: Path) -> str:
    return str(json.loads(delivery.read(path, 65536))["installation_id"])


def exercise_cycle(
    owner: Path,
    client: RecoveryOperator,
    receipt: dict[str, Any],
    definition: Path,
    operator: Callable[[str, list[str]], None],
    *,
    task_handover: bool = False,
) -> dict[str, Any]:
    """Own fixture volumes only; never install a task or stop the Docker daemon."""
    plan, installation = receipt["plan"], receipt["installation_id"]
    root = client.cache / ("egress-binding-" + installation)
    path = next(root.glob("generation-*/binding.json"))
    image = plan["image_id"]
    original_runner = client.runner

    def execute(args: Any, payload: bytes | None) -> bytes:
        try:
            return client.command(*args, payload=payload)
        except ValueError:
            # The fixture bridges two public transports with different safe
            # error namespaces; Docker.inspect still confirms exact absence.
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED") from None

    docker = Docker(client.project, installation, client.daemon, executor=execute)
    volumes: list[tuple[str, str]] = []
    task_before = definition.read_bytes()
    initial = {
        n: (owner / "client" / n).read_bytes()
        for n in ("ca.crt", "client.crt", "client.key")
    }
    try:
        for role in ("egress", "egress-status"):
            volume = docker.volume(role)
            volumes.append((volume, role))
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=[
                    "initialize",
                    "--root",
                    "/var/lib/aelev-material",
                    "--role",
                    role,
                ],
                volumes=[(volume, role, "/var/lib/aelev-material", False)],
                initialize_root=True,
            )
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=["seed", "--root", "/var/lib/aelev-material"],
            volumes=[
                (client.project + "_egress", "egress", "/var/lib/aelev-material", False)
            ],
            payload=encode(bundle(installation, "egress", initial)),
        )

        def offline(*args: Any) -> bytes:
            raise ValueError("ASC_INSTALL_DOCKER_FIXTURE_OFFLINE")

        client.runner = offline
        state = cycle.run(path, client)
        assert state["renewal_succeeded"] and not state["delivery_succeeded"]
        current = (owner / "client/client.crt").read_bytes()
        assert current != initial["client.crt"]
        client.runner = original_runner
        assert cycle.run(path, client)["phase"] == "COMPLETE"
        assert cycle.run(path, client)["phase"] == "COMPLETE"
        expected = {**initial, "client.crt": current}

        def verify() -> None:
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=["verify", "--root", "/var/lib/aelev-material"],
                volumes=[
                    (
                        client.project + "_egress",
                        "egress",
                        "/var/lib/aelev-material",
                        True,
                    )
                ],
                payload=encode(bundle(installation, "egress", expected)),
            )

        verify()
        if task_handover:
            exercise_task(path, definition, client)
            verify()
        operator(
            "provision.py",
            [
                "revoke",
                plan["identity"],
                "--directory",
                str(owner / "grants"),
                "--audit-directory",
                str(owner / "audit"),
                "--actor",
                "isolated-fixture",
            ],
        )
        revoked = snapshot(owner)
        for _ in range(2):
            rejected = cycle.run(path, client)
            assert not rejected["renewal_succeeded"] and rejected["delivery_succeeded"]
            assert rejected["renewal_code"] == "EGRESS_APPROVAL_REVOKED"
        assert snapshot(owner) == revoked
        assert not list((owner / "grants").glob("*.json"))
        verify()
        if not task_handover:
            assert definition.read_bytes() == task_before
        return {
            "real_offline_renewal_verified": True,
            "docker_delivery_recovered": True,
            "delivered_leaf_verified": True,
            "negative_report_delivered": True,
            "revoked_source_not_mutated": True,
            "key_and_trust_preserved": True,
            "fixture_timer_handover_verified": task_handover,
            "fixture_timer_removed": task_handover,
            "fixture_binding_rediscovery_verified": task_handover,
        }
    finally:
        client.runner = original_runner
        for volume, role in reversed(volumes):
            docker.require_owned("volume", volume, role)
            assert not client.command(
                "ps", "--all", "--filter", "volume=" + volume, "--format", "{{.ID}}"
            )
            client.command("volume", "rm", volume)


def run(
    endpoint: str,
    daemon: str,
    image: str,
    installer: str,
    provider: Path,
    *,
    maintenance: bool = False,
    task_handover: bool = False,
) -> dict[str, Any]:
    assert not task_handover or maintenance
    installation = str(uuid.uuid4())
    project = "asc-native-egress-proof-" + uuid.uuid4().hex[:12]
    with fixture_directory(project, task_handover) as temporary:
        root = Path(temporary).resolve()
        owner, cache, agents = root / "owner", root / "cache", root / "agents"
        owner.mkdir(mode=0o700)
        agents.mkdir(mode=0o700)
        identity = "spiffe://fixture.local/" + project
        ca, _ = credentials(owner, identity)
        for name in ("status", "grants", "audit", "state"):
            (owner / name).mkdir(mode=0o700)
        modules = {
            name: delivery.read(provider / name, 65536)
            for name in binding.packages.MODULES
        }
        release = hashlib.sha256(
            b"".join(name.encode() + modules[name] for name in binding.packages.MODULES)
        ).hexdigest()
        original = owner / "state" / ("runtime-" + release)
        original.mkdir(mode=0o700)
        for name, raw in modules.items():
            (original / name).write_bytes(raw)
            (original / name).chmod(0o600)
        grant: dict[str, Any] = {
            "schema_version": 1,
            "identity": identity,
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "mode": "EXPLORATION",
            "max_response_bytes": 131072,
            "timeout_seconds": 1,
            "max_concurrency": 1,
            "per_host_interval_seconds": 0.1,
            "credential_scopes": {},
            "post_scopes": {},
        }
        declaration = owner / "client/grant.json"
        declaration.write_text(json.dumps(grant))
        declaration.chmod(0o600)

        def operator(module: str, args: list[str]) -> None:
            result = subprocess.run(
                [sys.executable, "-B", str(original / module), *args],
                capture_output=True,
                check=False,
                timeout=60,
            )
            if result.returncode:
                raise ValueError("ASC_INSTALL_EGRESS_FIXTURE_ENROLLMENT_FAILED")

        operator(
            "provision.py",
            [
                "apply",
                str(declaration),
                "--directory",
                str(owner / "grants"),
                "--audit-directory",
                str(owner / "audit"),
                "--actor",
                "isolated-fixture",
            ],
        )
        operator(
            "renewal.py",
            [
                "enroll",
                "--state-directory",
                str(owner / "state"),
                "--grant",
                str(declaration),
                "--issuer",
                str(owner / "issuer"),
                "--client-directory",
                str(owner / "client"),
                "--status-directory",
                str(owner / "status"),
                "--grants-directory",
                str(owner / "grants"),
                "--audit-directory",
                str(owner / "audit"),
                "--actor",
                "isolated-fixture",
            ],
        )
        label = (
            "com.aelev.egress-renewal."
            + hashlib.sha256(str(owner / "state").encode()).hexdigest()[:16]
        )
        definition = agents / (label + ".plist")
        definition.write_bytes(
            plistlib.dumps(
                {
                    "Label": label,
                    "ProgramArguments": [
                        sys.executable,
                        str(original / "renewal.py"),
                        "once",
                        "--state-directory",
                        str(owner / "state"),
                    ],
                    "RunAtLoad": True,
                    "StartInterval": 60,
                    "EnvironmentVariables": {"PATH": os.environ.get("PATH", "")},
                }
            )
        )
        definition.chmod(0o600)
        value = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation,
            "code": "ASC_INSTALL_EGRESS_BINDING_PREPARED",
            "identity": identity,
            "ca_sha256": hashlib.sha256(ca).hexdigest(),
            "project": project,
            "daemon_id": daemon,
            "image_id": installer,
            "preparation_sha256": "a" * 64,
            "configuration_sha256": "b" * 64,
            "source_paths": {
                "egress": str(owner / "client"),
                "egress-status": str(owner / "status"),
            },
            "installation_ready": False,
            "queue_resumed": False,
        }
        client = RecoveryOperator(
            endpoint=endpoint, daemon_id=daemon, project=project, cache=cache
        )
        before, task_before = snapshot(owner), definition.read_bytes()
        try:
            with patch.object(binding, "agents_directory", return_value=agents):
                first = binding.prepare(value, client, installation, image)
                assert binding.prepare(value, client, installation, image) == first
            assert snapshot(owner) == before and definition.read_bytes() == task_before
            assert first["plan"]["provider_directory"] == str(original)
            assert first["plan"]["provider_modules"] == {
                name: hashlib.sha256(raw).hexdigest() for name, raw in modules.items()
            }
            selected = cache / ("egress-binding-" + installation)
            assert binding.current(selected)[1] == first
            assert len(list(selected.glob("generation-*"))) == 1
            result: dict[str, Any] = {
                "real_public_artifact_acquired": True,
                "real_readonly_operator_verified": True,
                "original_operator_preserved": True,
                "task_bytes_preserved": True,
                "approval_audit_keys_grant_unchanged": True,
                "repeat_verified": True,
                "timer_installed": False,
                "queue_resumed": False,
                "working_runtime_targeted": False,
                "binding_export_is_fixture": True,
            }
            if maintenance:
                result.update(
                    exercise_cycle(
                        owner,
                        client,
                        first,
                        definition,
                        operator,
                        task_handover=task_handover,
                    )
                )
            if task_handover:
                result["timer_installed"] = True
                result["timer_scope"] = "isolated_fixture_only"
            return result
        finally:
            identifiers = (
                client.command(
                    "ps",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    "label=io.aelev.role=egress-operator-package",
                    "--filter",
                    "label=io.aelev.installation=" + installation,
                    "--format",
                    "{{.ID}}",
                )
                .decode()
                .splitlines()
            )
            assert len(identifiers) <= 1
            for identifier in identifiers:
                shell = json.loads(
                    client.command(
                        "container", "inspect", identifier, "--format", "{{json .}}"
                    )
                )
                assert shell["Id"] == identifier and shell["Image"] == image
                assert shell["State"]["Status"] == "created" and not shell["Mounts"]
                labels = shell["Config"]["Labels"]
                assert (
                    labels["io.aelev.installation"] == installation
                    and labels["io.aelev.project"] == project
                )
                assert (
                    labels["io.aelev.role"] == "egress-operator-package"
                    and labels["io.aelev.owner"] == "advance-screening"
                )
                client.command("container", "rm", identifier)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--provider-image", required=True)
    parser.add_argument("--installer-image", required=True)
    parser.add_argument("--original-provider", required=True, type=Path)
    parser.add_argument("--maintenance", action="store_true")
    parser.add_argument("--task-handover", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.endpoint,
                args.daemon_id,
                args.provider_image,
                args.installer_image,
                args.original_provider,
                maintenance=args.maintenance,
                task_handover=args.task_handover,
            ),
            sort_keys=True,
        )
    )
