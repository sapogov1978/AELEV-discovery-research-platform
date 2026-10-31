"""Inspect Compose reuse of disposable retired/current networkless containers."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from test_installation_plan import public_plan

from advance_screening.installation_configuration import control_model, environment
from advance_screening.installation_plan import Plan
from advance_screening.installation_scope import ROLES


def full_recipe_hashes(command: list[str], image: str, root: Path) -> dict[str, Any]:
    """Compare both engines on the full canonical compiled public fixture."""
    variables = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }
    plan = Plan.model_validate(public_plan())
    variables.update(environment(plan))
    resolved = subprocess.run(
        [
            *command,
            "compose",
            "--env-file",
            os.devnull,
            "--profile",
            "*",
            "-f",
            str(Path(__file__).resolve().parents[1] / "compose.source.yml"),
            "config",
            "--no-env-resolution",
            "--format",
            "json",
        ],
        env=variables,
        check=True,
        capture_output=True,
        timeout=30,
    )
    model = control_model(json.loads(resolved.stdout), plan, {})
    payload = json.dumps(model).encode()
    recipe = root / "full.compose.json"
    recipe.write_bytes(payload)
    native = subprocess.run(
        [
            *command,
            "compose",
            "--env-file",
            os.devnull,
            "--profile",
            "*",
            "-f",
            str(recipe),
            "config",
            "--hash",
            "*",
        ],
        env=variables,
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    operator = subprocess.run(
        [
            *command,
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "128m",
            "--pids-limit",
            "32",
            "--entrypoint",
            "docker",
            image,
            "compose",
            "--env-file",
            "/dev/null",
            "--profile",
            "*",
            "-f",
            "-",
            "config",
            "--hash",
            "*",
        ],
        input=payload,
        env=variables,
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    native_hashes = dict(line.split() for line in native.decode().splitlines())
    operator_hashes = dict(line.split() for line in operator.decode().splitlines())
    assert native_hashes == operator_hashes
    assert {"advance-screening-" + role for role in ROLES} <= set(native_hashes)
    return {
        "all_service_hashes_equal": True,
        "services_compared": len(native_hashes),
        "persistent_roles_compared": len(ROLES),
    }


def prove(endpoint: str, daemon_id: str, image: str) -> dict[str, Any]:
    if not endpoint.startswith("unix:///") or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", image
    ):
        raise ValueError("LOCAL_IMMUTABLE_FIXTURE_REQUIRED")
    command = ["docker", "--host", endpoint]
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }

    def execute(args: list[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*command, *args],
            input=payload,
            capture_output=True,
            timeout=60,
            env=environment,
        )
        if result.returncode:
            raise ValueError("COMPOSE_FIXTURE_OPERATION_FAILED")
        return result.stdout

    assert execute(["info", "--format", "{{.ID}} "]).decode().strip() == daemon_id
    metadata = json.loads(execute(["image", "inspect", image]))[0]
    assert metadata["Id"] == image
    project = "asc-compose-proof-" + uuid.uuid4().hex[:10]
    installation = str(uuid.uuid4())
    name = project + "-worker"
    labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": installation,
        "io.aelev.project": project,
        "io.aelev.role": "compose-fixture",
    }
    created: list[str] = []
    with tempfile.TemporaryDirectory(prefix=project) as temporary:
        root = Path(temporary)
        parity = full_recipe_hashes(command, image, root)
        service = {
            "image": image,
            "container_name": name,
            "read_only": True,
            "restart": "no",
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "network_mode": "none",
            "entrypoint": ["python", "-I", "-S", "-c"],
            "command": ["import time;time.sleep(600)"],
            "mem_limit": "67108864",
            "pids_limit": 16,
            "labels": labels,
        }
        model = {"name": project, "services": {"advance-screening-worker": service}}
        payload = json.dumps(model).encode()
        recipe = root / "runtime.compose.json"
        recipe.write_bytes(payload)
        prefix = [
            "compose",
            "--project-name",
            project,
            "--env-file",
            os.devnull,
            "-f",
            str(recipe),
        ]
        native_hash = (
            execute([*prefix, "config", "--hash", "advance-screening-worker"])
            .decode()
            .strip()
        )
        operator_hash = (
            execute(
                [
                    "run",
                    "--rm",
                    "-i",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--memory",
                    "128m",
                    "--pids-limit",
                    "32",
                    "--entrypoint",
                    "docker",
                    image,
                    "compose",
                    "--project-name",
                    project,
                    "--env-file",
                    "/dev/null",
                    "-f",
                    "-",
                    "config",
                    "--hash",
                    "advance-screening-worker",
                ],
                payload,
            )
            .decode()
            .strip()
        )
        assert re.fullmatch(r"advance-screening-worker [a-f0-9]{64}", native_hash)
        assert re.fullmatch(r"advance-screening-worker [a-f0-9]{64}", operator_hash)
        checksum = operator_hash.split()[1]

        def create(container_name: str, config_hash: str) -> str:
            args = [
                "create",
                "--name",
                container_name,
                "--read-only",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--restart",
                "no",
                "--memory",
                "67108864",
                "--pids-limit",
                "16",
            ]
            for key, value in {
                **labels,
                "com.docker.compose.project": project,
                "com.docker.compose.service": "advance-screening-worker",
                "com.docker.compose.config-hash": config_hash,
                "com.docker.compose.oneoff": "False",
                "com.docker.compose.container-number": "1",
                "com.docker.compose.image": image,
            }.items():
                args += ["--label", key + "=" + value]
            identifier = (
                execute(
                    [
                        *args,
                        "--entrypoint",
                        "python",
                        image,
                        "-I",
                        "-S",
                        "-c",
                        "import time;time.sleep(600)",
                    ]
                )
                .decode()
                .strip()
            )
            assert re.fullmatch(r"[a-f0-9]{64}", identifier)
            created.append(identifier)
            return identifier

        def dry_run() -> dict[str, Any]:
            result = subprocess.run(
                [
                    *command,
                    *prefix[:1],
                    "--dry-run",
                    *prefix[1:],
                    "up",
                    "-d",
                    "--no-build",
                    "--pull",
                    "never",
                    "--no-deps",
                    "advance-screening-worker",
                ],
                capture_output=True,
                timeout=60,
                env=environment,
            )
            return {
                "exit_code": result.returncode,
                "stdout": result.stdout.decode(),
                "stderr": result.stderr.decode(),
            }

        try:
            retired = create(name + "-retired", "a" * 64)
            execute(["start", retired])
            execute(["stop", "--time", "1", retired])
            assert (
                json.loads(execute(["inspect", retired]))[0]["State"]["Status"]
                == "exited"
            )
            current = create(name, checksum)
            execute(["start", current])
            execute(["update", "--restart", "on-failure:2", current])
            with_retired = dry_run()
            before = json.loads(execute(["inspect", current]))[0]
            execute(["rm", retired])
            created.remove(retired)
            without_retired = dry_run()
            after = json.loads(execute(["inspect", current]))[0]
            assert before["Id"] == after["Id"] and before["State"] == after["State"]
            assert before["RestartCount"] == after["RestartCount"] == 0
            assert (
                before["HostConfig"]["RestartPolicy"]
                == after["HostConfig"]["RestartPolicy"]
            )
            return {
                "project": project,
                "full_recipe_parity": parity,
                "installation_id": installation,
                "native_hash": native_hash,
                "operator_hash": operator_hash,
                "hashes_equal": native_hash == operator_hash,
                "with_retired": with_retired,
                "without_retired": without_retired,
                "current_container_unchanged": True,
                "fixture_containers_removed": True,
                "working_runtime_targeted": False,
            }
        finally:
            for identifier in reversed(created):
                value = json.loads(execute(["inspect", identifier]))[0]
                assert (
                    value["Config"]["Labels"]["io.aelev.installation"] == installation
                )
                assert value["HostConfig"]["ReadonlyRootfs"] and not value["Mounts"]
                assert value["HostConfig"]["NetworkMode"] == "none"
                if value["State"]["Running"]:
                    execute(["stop", "--time", "1", identifier])
                execute(["rm", identifier])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.endpoint, args.daemon_id, args.image), sort_keys=True))
