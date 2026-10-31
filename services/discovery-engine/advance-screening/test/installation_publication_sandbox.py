"""Exercise native publication with all real compiled services, never compose up."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from test_installation_plan import public_plan

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host-runtime"))
import asc_host_compose as publication  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

from advance_screening.installation_configuration import (  # noqa: E402
    control_model,
    environment,
)
from advance_screening.installation_plan import Plan  # noqa: E402
from advance_screening.installation_scope import ROLES  # noqa: E402
from advance_screening.json_codec import encode  # noqa: E402


def prove(endpoint: str, daemon_id: str, image: str) -> dict[str, Any]:
    command = ["docker", "--host", endpoint]
    variables = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AELEV_", "DOCKER_", "COMPOSE_"))
    }

    def execute(
        args: list[str],
        payload: bytes | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> bytes:
        result = subprocess.run(
            [*command, *args],
            input=payload,
            capture_output=True,
            timeout=60,
            env=variables if env is None else env,
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_PUBLICATION_FIXTURE_FAILED")
        return result.stdout

    assert execute(["info", "--format", "{{.ID}}"]).decode().strip() == daemon_id
    metadata = json.loads(execute(["image", "inspect", image]))[0]
    assert metadata["Id"] == image
    source = public_plan()
    source["control"]["project"] = "asc-publication-proof-" + uuid.uuid4().hex[:10]
    plan = Plan.model_validate(source)
    resolved = json.loads(
        execute(
            [
                "compose",
                "--env-file",
                os.devnull,
                "--profile",
                "*",
                "-f",
                str(ROOT / "compose.source.yml"),
                "config",
                "--no-env-resolution",
                "--format",
                "json",
            ],
            env={**variables, **environment(plan)},
        )
    )
    model = control_model(resolved, plan, {})
    generation = "c" * 64
    for name, service in model["services"].items():
        service["image"] = image
        if name.removeprefix("advance-screening-") in ROLES:
            service["labels"]["io.aelev.deployment"] = generation
    raw = encode(model)
    operator_hashes = execute(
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
            "--no-healthcheck",
            "--label",
            "io.aelev.fixture=compose-publication-proof",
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
        raw,
    )
    hashes = dict(line.split() for line in operator_hashes.decode().splitlines())
    assert len(hashes) == len(model["services"])
    with tempfile.TemporaryDirectory(prefix="asc-publication-proof-") as temporary:
        directory = Path(temporary).resolve()
        service_root = directory / "service"
        service_root.mkdir(mode=0o700)
        cache = directory / "cache"
        cache.mkdir(mode=0o700)
        entry = (ROOT / "compose.yml").read_bytes()
        (service_root / "compose.yml").write_bytes(entry)
        original = (
            "# preserved fixture\nAELEV_ASC_COMPOSE_PROJECT="
            + plan.control.project
            + "\nAELEV_ASC_FIXTURE_NOTE='keep this byte-for-byte'\n"
        ).encode()
        (service_root / ".env").write_bytes(original)
        (service_root / ".env").chmod(0o600)
        client = RecoveryOperator(
            endpoint=endpoint,
            daemon_id=daemon_id,
            project=plan.control.project,
            cache=cache,
        )
        value = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "project": plan.control.project,
            "daemon_id": daemon_id,
            "code": "ASC_INSTALL_COMPOSE_PUBLICATION_PREPARED",
            "generation": generation,
            "activation_sha256": "d" * 64,
            "recipe_sha256": hashlib.sha256(raw).hexdigest(),
            "recipe_base64": base64.b64encode(raw).decode(),
            "entry_sha256": hashlib.sha256(entry).hexdigest(),
            "service_hashes": hashes,
            "predecessors_removed": True,
            "recovery_transferred": True,
            "installation_ready": False,
            "queue_resumed": False,
        }
        result = publication.install(value, client, plan.installation_id, service_root)
        env_after = (service_root / ".env").read_bytes()
        assert env_after.startswith(original)
        assert (
            publication.install(value, client, plan.installation_id, service_root)
            == result
        )
        assert (service_root / ".env").read_bytes() == env_after
        # Same nested include shape as the aggregate; no definitions duplicated.
        (directory / "compose.yml").write_text(
            "name: "
            + plan.control.project
            + "\ninclude:\n  - path: ./service/compose.yml\n"
            "    project_directory: ./service\n    env_file: ./service/.env\n"
        )
        combined = execute(
            [
                "compose",
                "--env-file",
                os.devnull,
                "--profile",
                "*",
                "-f",
                str(directory / "compose.yml"),
                "config",
                "--hash",
                "*",
            ]
        )
        assert dict(line.split() for line in combined.decode().splitlines()) == hashes
        assert not execute(
            [
                "container",
                "ls",
                "--all",
                "--filter",
                "label=com.docker.compose.project=" + plan.control.project,
                "--format",
                "{{.ID}}",
            ]
        )
        return {
            "all_service_hashes_equal": True,
            "services_compared": len(hashes),
            "selector_reconciled": True,
            "unrelated_env_bytes_preserved": True,
            "standalone_and_nested_include_equal": True,
            "working_runtime_targeted": False,
            "compose_up_requested": False,
            "queue_resumed": False,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.endpoint, args.daemon_id, args.image), sort_keys=True))
