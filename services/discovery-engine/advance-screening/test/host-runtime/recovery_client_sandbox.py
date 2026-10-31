"""Explicit real public-operator test on nine disposable targets, never AELEV data."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_recovery as client  # noqa: E402

from advance_screening.installation_recovery import command  # noqa: E402
from advance_screening.installation_scope import ROLES  # noqa: E402


def prove(reference: str, endpoint: str, cache: Path, root: Path) -> dict[str, Any]:
    if (
        root.exists()
        or root.is_symlink()
        or not root.name.startswith("asc-recovery-sandbox-")
    ):
        raise ValueError("FRESH_ISOLATED_TEST_ROOT_REQUIRED")
    project = "asc-recovery-proof-" + uuid.uuid4().hex[:10]
    root.mkdir(mode=0o700)
    base = ["docker", "--host", endpoint]

    def docker(*args: str) -> bytes:
        return subprocess.check_output(
            base + list(args), stderr=subprocess.PIPE, timeout=45
        )

    def inspect(identifier: str) -> dict[str, Any]:
        return json.loads(docker("inspect", identifier))[0]

    daemon = docker("info", "--format", "{{.ID}}").decode().strip()
    operator = client.RecoveryOperator(
        endpoint=endpoint, daemon_id=daemon, project=project, cache=cache
    )
    image, bundle = operator.acquire(reference)
    # The test uses only the producer's acquired public artifact, never imports
    # sibling infrastructure source or reads its working journal/timer.
    sys.path.insert(0, str(bundle))
    public = importlib.import_module("recovery")
    native = importlib.import_module("recovery_host")
    if Path(public.__file__).resolve() != bundle / "recovery.py":
        raise ValueError("PUBLIC_FIXTURE_ARTIFACT_MISMATCH")
    state = root / "journal"
    state.mkdir(mode=0o700)
    fixture = {
        "schema_version": 1,
        "daemon": daemon,
        "docker": operator.docker,
        "endpoint": endpoint,
        "targets": {},
    }
    public.commit(state, fixture)
    identifiers: list[str] = []
    timer_created = False
    previous: list[dict[str, Any]] = []
    expected_attempts: dict[str, int] = {}
    label = "com.aelev.recovery." + hashlib.sha256(str(state).encode()).hexdigest()[:16]
    plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    if plist.exists():
        raise ValueError("FIXTURE_TIMER_ALREADY_EXISTS")

    def create(role: str) -> dict[str, Any]:
        name = project + "-advance-screening-" + role + "-1"
        identifier = (
            docker(
                "run",
                "--detach",
                "--name",
                name,
                "--label",
                "io.aelev.owner=advance-screening",
                "--label",
                "io.aelev.recovery-fixture=" + project,
                "--label",
                "com.docker.compose.project=" + project,
                "--label",
                "com.docker.compose.service=advance-screening-" + role,
                "--label",
                "com.docker.compose.config-hash=" + "a" * 64,
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--memory",
                "32m",
                "--pids-limit",
                "16",
                "--restart",
                "no",
                "--health-cmd",
                "exit 0",
                "--health-interval",
                "2s",
                "--health-timeout",
                "1s",
                "--entrypoint",
                "/bin/sleep",
                image,
                "1200",
            )
            .decode()
            .strip()
        )
        identifiers.append(identifier)
        deadline = time.monotonic() + 45
        while True:
            row = inspect(identifier)
            if row["State"].get("Health", {}).get("Status") == "healthy":
                return row
            if time.monotonic() >= deadline or not row["State"]["Running"]:
                raise ValueError("FIXTURE_HEALTH_NOT_CONFIRMED")
            time.sleep(0.2)

    try:
        for index, role in enumerate(sorted(ROLES)):
            row = create(role)
            previous.append(row)
            public.enroll(state, row["Name"].removeprefix("/"), None)
            expected_attempts[row["Name"].removeprefix("/")] = (0, 1, 3)[index % 3]
        fixture = json.loads((state / "state.json").read_text())
        for name, attempts in expected_attempts.items():
            # Synthetic lifetime history only in this separate test journal.
            fixture["targets"][name].update(
                attempts=attempts,
                policy_limit=3 - attempts,
                blocked=attempts == 3,
                code="CIRCUIT_OPEN" if attempts == 3 else "OBSERVING",
            )
            docker(
                "update",
                "--restart",
                "no" if attempts == 3 else "on-failure:" + str(3 - attempts),
                name,
            )
        public.commit(state, fixture)
        captured = {
            "schema_version": 1,
            "daemon_id": daemon,
            "action": "status",
            "targets": [
                {"name": r["Name"].removeprefix("/"), "expected": public.fingerprint(r)}
                for r in previous
            ],
        }
        # Exercise the actual new native read-only entry before any timer is
        # installed. This is a Mac process proof, not Linux/Windows attestation.
        before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
        native_status = client.receipt(
            subprocess.check_output(
                [
                    sys.executable,
                    "-B",
                    "-S",
                    str(bundle / "recovery_host.py"),
                    "--state",
                    str(state),
                    "--image",
                    image,
                ],
                input=json.dumps(captured).encode(),
                stderr=subprocess.PIPE,
                timeout=120,
                env=artifacts.child_environment(),
            ),
            captured,
            daemon,
        )
        assert {
            p.name: p.read_bytes() for p in state.iterdir() if p.is_file()
        } == before
        assert {
            n: r["attempts"] for n, r in native_status["targets"].items()
        } == expected_attempts
        assert not plist.exists()
        public.install(state)
        timer_created = True
        initial = operator.run(captured, image=reference, state=state)
        suspended = operator.run(
            command(captured, "suspend"), image=reference, state=state
        )
        for answer in (initial, suspended):
            assert {
                name: r["attempts"] for name, r in answer["targets"].items()
            } == expected_attempts
        next_rows: list[dict[str, Any]] = []
        for old in previous:
            name = old["Name"].removeprefix("/")
            # The owner handover, not public suspend, disables native policy.
            # This fixture models that explicit prerequisite before stopping.
            docker("update", "--restart", "no", old["Id"])
            docker("stop", "--timeout", "2", old["Id"])
            docker("rename", old["Id"], name + "-predecessor")
            next_rows.append(
                create(
                    old["Config"]["Labels"]["com.docker.compose.service"].removeprefix(
                        "advance-screening-"
                    )
                )
            )
        replacements = {
            row["Name"].removeprefix("/"): (inspect(row["Id"])["RestartCount"], image)
            for row in previous
        }
        request = command(captured, "replace", replacements=replacements)
        answer = operator.run(request, image=reference, state=state)
        repeated = operator.run(request, image=reference, state=state)
        assert repeated == answer
        assert all(
            inspect(row["Id"])["State"]["Running"] is False
            and inspect(row["Id"])["HostConfig"]["RestartPolicy"]
            == {"Name": "no", "MaximumRetryCount": 0}
            for row in previous
        )
        assert native.loaded(f"gui/{os.getuid()}/{label}")
        for row in next_rows:
            name = row["Name"].removeprefix("/")
            current = inspect(row["Id"])
            target = answer["targets"][name]
            remaining = max(0, 3 - expected_attempts[name])
            assert (
                target["attempts"] == expected_attempts[name]
                and target["policy_limit"] == remaining
            )
            assert (
                target["expected"]["id"] == current["Id"]
                and current["RestartCount"] == 0
            )
            assert current["State"]["StartedAt"] == row["State"]["StartedAt"]
            assert current["HostConfig"]["RestartPolicy"] == {
                "Name": "on-failure" if remaining else "no",
                "MaximumRetryCount": remaining,
            }
        report = {
            "code": "ASC_PUBLIC_RECOVERY_HANDOFF_VERIFIED",
            "targets": 9,
            "image": image,
            "budgets": sorted(expected_attempts.values()),
            "remaining": sorted(3 - v for v in expected_attempts.values()),
            "repeat_redispatches": 0,
            "stopped_predecessors_retained_during_handoff": 9,
            "timer_restored": True,
            "working_journal_used": False,
            "native_status_without_timer_or_writes": True,
            "source_project": project,
            "root": str(root),
        }
        artifacts.save(root / "result.json", report)
        return report
    finally:
        # Do not destroy a fixture while a confirmed live public CLI may write.
        marker = state / "container-maintenance.json"
        if marker.exists():
            operation = json.loads(marker.read_text())
            helper = operation.get("container_id")
            if helper and inspect(helper)["State"]["Running"]:
                raise ValueError("FIXTURE_OPERATOR_STILL_RUNNING_PRESERVED")
        if timer_created:
            domain = f"gui/{os.getuid()}/{label}"
            if native.loaded(domain):
                subprocess.run(
                    ["launchctl", "bootout", domain],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
            if native.loaded(domain):
                raise ValueError("FIXTURE_TIMER_STOP_UNCONFIRMED")
            actual = json.loads((state / "state.json").read_text())
            assert set(actual["targets"]) == set(expected_attempts)
            plist.unlink()
        for identifier in identifiers:
            row = inspect(identifier)
            if (
                row["Image"] != image
                or row["Mounts"]
                or row["Config"]["Labels"].get("io.aelev.recovery-fixture") != project
            ):
                raise ValueError("FIXTURE_CLEANUP_SCOPE_CHANGED")
            if row["State"]["Running"]:
                docker("stop", "--timeout", "2", identifier)
            docker("rm", identifier)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            prove(args.image, args.endpoint, args.cache, args.root), sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
