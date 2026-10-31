"""Opt-in real Docker check of configuration only, never a working deployment."""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import uuid
from typing import Any

from test_installation_bindings import fixture, state_fixture
from test_installation_plan import public_plan

from advance_screening.installation_bindings import ExistingBindings, derive
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import artifacts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--docker-host", required=True)
    parser.add_argument("--materials-only", action="store_true")
    parser.add_argument("--existing-fixture", action="store_true")
    parser.add_argument("--network-subnets", nargs=2)
    args = parser.parse_args()
    if args.existing_fixture and not args.materials_only:
        raise ValueError("synthetic existing fixture is restricted to material checks")
    if (
        not args.docker_host.startswith("unix:///")
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,511}", args.image) is None
    ):
        raise ValueError("local Unix Docker endpoint and exact image required")

    def call(
        *arguments: str,
        raw: bytes | None = None,
        expected: int = 0,
        timeout: int = 180,
    ) -> bytes:
        result = subprocess.run(
            ["docker", "--host", args.docker_host, *arguments],
            input=raw,
            check=False,
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode != expected:
            raise RuntimeError(
                "isolated configuration check failed: "
                + str(result.returncode)
                + ": "
                + result.stderr.decode()[-3000:]
            )
        return result.stdout if expected == 0 else result.stderr

    def current() -> dict[str, str]:
        identifiers = call("ps", "--all", "--quiet", "--no-trunc").decode().splitlines()
        if not identifiers:
            return {}
        if any(re.fullmatch(r"[a-f0-9]{64}", item) is None for item in identifiers):
            raise ValueError("invalid container inventory")
        raw = call(
            "inspect",
            "--format",
            "{{.Id}} {{.Name}} {{.State.StartedAt}} {{.RestartCount}}",
            *identifiers,
        )
        return dict(line.split(" ", 1) for line in raw.decode().splitlines())

    def baseline_changes() -> list[dict[str, str | None]]:
        after = current()
        return [
            {"container": key, "before": value, "after": after.get(key)}
            for key, value in baseline.items()
            if after.get(key) != value
        ]

    image = json.loads(call("image", "inspect", "--format", "{{json .}}", args.image))
    if re.fullmatch(r"sha256:[a-f0-9]{64}", image.get("Id", "")) is None:
        raise ValueError("image digest unconfirmed")
    args.image = image["Id"]
    identifier = str(uuid.uuid4())
    project = "asc-config-check-" + uuid.uuid4().hex[:12]
    document = public_plan()
    document["installation_id"] = identifier
    document["control"]["project"] = project
    document["images"]["installer"] = args.image
    if args.network_subnets:
        document["networks"] = dict(
            zip(("access", "telemetry"), args.network_subnets, strict=True)
        )
    info = json.loads(call("info", "--format", "{{json .}}"))
    if info["OSType"] != "linux":
        raise ValueError("Linux Docker daemon required")
    baseline = current()
    volumes = ("operator", "ui-nginx", "ui-public", "observation-configuration")
    projection: ExistingBindings | None = None
    if args.existing_fixture:
        _, inventory, ui, model = fixture()
        inventory["installation_id"] = identifier
        inventory["source_project"] = project
        for row in inventory["containers"]:
            if row["role"] == "status-publisher":
                row["environment"]["AELEV_ASC_PRESENTATION_UI_MODULE_ID"] = identifier
        from test_installation_networks import network_fixture

        projection = derive(
            inventory, ui, model, {}, state_fixture(inventory), network_fixture()
        )
        volumes += ("model-release",)
    networks = ("access", "telemetry")

    def labels(role: str) -> dict[str, str]:
        return {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": identifier,
            "io.aelev.project": project,
            "io.aelev.role": role,
        }

    def inspect(kind: str, role: str) -> dict[str, Any] | None:
        name = project + "_" + role
        listing = call(kind, "ls", "--filter", "name=" + name, "--format", "{{json .}}")
        if not listing.strip():
            return None
        value = json.loads(call(kind, "inspect", "--format", "{{json .}}", name))
        if value.get("Name") != name or value.get("Labels") != labels(role):
            raise ValueError("test resource ownership changed; preserved")
        return value

    def run(*, expected: int = 0) -> dict[str, Any]:
        ownership = [
            value
            for key, item in labels("test-operator").items()
            for value in ("--label", key + "=" + item)
        ]
        raw = call(
            "run",
            "--rm",
            "-i",
            "--read-only",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "384m",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/tmp:size=16m,mode=1777",
            "--name",
            project + "-operator-check",
            *ownership,
            "--mount",
            "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
            "--mount",
            "type=volume,source="
            + project
            + "_operator,target=/var/lib/aelev-installation",
            args.image,
            "--plan",
            "-",
            "--daemon-id",
            info["ID"],
            raw=json.dumps(document).encode(),
            expected=expected,
            timeout=900,
        )
        return json.loads(raw) if raw else {}

    def create_volume(role: str) -> None:
        assert inspect("volume", role) is None
        command = ["volume", "create"]
        for key, value in labels(role).items():
            command += ["--label", key + "=" + value]
        call(*command, project + "_" + role)

    def materials_only() -> None:
        _, bundles = artifacts(Plan.model_validate(document), existing=projection)
        for role, files in bundles.items():
            create_volume(role)
            mount = (
                "type=volume,source="
                + project
                + "_"
                + role
                + ",target=/var/lib/aelev-material"
            )
            common = [
                "run",
                "--rm",
                "--read-only",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
            ]
            for key, value in labels("operator-task").items():
                common += ["--label", key + "=" + value]
            call(
                *common,
                "--user",
                "0:0",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "FOWNER",
                "--mount",
                mount,
                "--entrypoint",
                "python",
                args.image,
                "-m",
                "advance_screening.installation_material",
                "initialize",
                "--root",
                "/var/lib/aelev-material",
                "--role",
                role,
            )
            payload = json.dumps(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "installation_id": identifier,
                    "role": role,
                    "files": {
                        name: base64.b64encode(raw).decode()
                        for name, raw in files.items()
                    },
                }
            ).encode()
            for action in ("seed", "verify", "seed", "verify"):
                output = call(
                    *common,
                    "-i",
                    "--user",
                    "10001:10001",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--mount",
                    mount + (",readonly" if action == "verify" else ""),
                    "--entrypoint",
                    "python",
                    args.image,
                    "-m",
                    "advance_screening.installation_material",
                    action,
                    "--root",
                    "/var/lib/aelev-material",
                    raw=payload,
                )
                if action == "verify":
                    assert json.loads(output)["ready"] is True
        changes = baseline_changes()
        print(
            json.dumps(
                {
                    "material_delivery_and_repeat": "VERIFIED",
                    "volumes": len(bundles),
                    "full_preparation": "NOT_RUN",
                    "existing_source": (
                        "SYNTHETIC_FIXTURE" if args.existing_fixture else "NOT_USED"
                    ),
                    "model_run": False,
                    "baseline_containers": len(baseline),
                    "baseline_changes": changes,
                }
            )
        )
        assert not changes, "pre-existing containers changed: " + json.dumps(changes)

    def cleanup_containers() -> None:
        for wanted_role in ("test-operator", "operator-task"):
            raw = call(
                "ps",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                "label=io.aelev.installation=" + identifier,
                "--filter",
                "label=io.aelev.role=" + wanted_role,
            )
            identifiers = raw.decode().splitlines()
            if len(identifiers) > 8 or any(
                re.fullmatch(r"[a-f0-9]{64}", item) is None for item in identifiers
            ):
                raise ValueError("test cleanup scope unconfirmed")
            for container in identifiers:
                record = json.loads(
                    call("container", "inspect", "--format", "{{json .}}", container)
                )
                actual = record.get("Config", {}).get("Labels", {})
                if (
                    record.get("Id") != container
                    or record.get("Image") != args.image
                    or any(
                        actual.get(key) != value
                        for key, value in labels(wanted_role).items()
                    )
                ):
                    raise ValueError("test container ownership changed; preserved")
                call("rm", "--force", container)

    try:
        if args.materials_only:
            materials_only()
            return
        # A unique new name is checked before creating the only initial volume.
        create_volume("operator")
        first = run()
        assert first["configuration"] == "COMPLETE"
        assert (
            first["installation_ready"] is False and first["runtime_started"] is False
        )
        assert first["queue_resumed"] is False
        assert first == run()
        for role in volumes:
            assert inspect("volume", role) is not None
        for role in networks:
            assert inspect("network", role) is not None
        # Change only a generated public fixture, then verify sticky DRIFT.
        call(
            "run",
            "--rm",
            "--read-only",
            "--network",
            "none",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            "type=volume,source="
            + project
            + "_ui-public,target=/var/lib/aelev-material",
            "--entrypoint",
            "python",
            args.image,
            "-c",
            "from pathlib import Path; "
            "Path('/var/lib/aelev-material/runtime-config.json')"
            ".write_bytes(b'changed-test-fixture')",
        )
        assert run(expected=1)["code"] == "ASC_INSTALL_RESOURCE_CHANGED"
        assert run(expected=1)["code"] == "ASC_INSTALL_RESOURCE_CHANGED"
        changes = baseline_changes()
        print(
            json.dumps(
                {
                    "configuration": "COMPLETE",
                    "repeat": "VERIFIED",
                    "drift": "BLOCKED",
                    "working_deployment_used": False,
                    "model_run": False,
                    "baseline_containers": len(baseline),
                    "baseline_changes": changes,
                }
            )
        )
        assert not changes, "pre-existing containers changed: " + json.dumps(changes)
    finally:
        # Remove only freshly inspected, exactly labelled disposable test data.
        cleanup_containers()
        for role in reversed(volumes):
            if inspect("volume", role) is not None:
                call("volume", "rm", project + "_" + role)
        for role in networks:
            if inspect("network", role) is not None:
                call("network", "rm", project + "_" + role)


if __name__ == "__main__":
    main()
