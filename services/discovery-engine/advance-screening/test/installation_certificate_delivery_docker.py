"""Opt-in delivery proof with only new isolated volumes and synthetic keys."""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import test_installation_certificate_delivery as fixtures
import test_installation_egress_delivery as pki

from advance_screening.installation_docker import Docker
from advance_screening.installation_egress_delivery import bundle
from advance_screening.json_codec import encode


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--docker-host", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--diagnostic", action="store_true")
    args = parser.parse_args()
    cli = ["docker", "--host", args.docker_host]

    def execute(command: Any, payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*cli, *command],
            input=payload,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if result.returncode:
            # This opt-in fixture contains only generated test certificates.
            # Preserve its traceback privately; never enable this in runtime.
            if command[0] == "run":
                sys.stderr.buffer.write(result.stderr)
            try:
                failure: Any = json.loads(result.stderr)
                if isinstance(failure, dict):
                    failure = cast(dict[str, Any], failure)
                    if isinstance(failure.get("code"), str):
                        raise ValueError(failure["code"])
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    assert (
        json.loads(execute(["info", "--format", "{{json .}}"]))["ID"] == args.daemon_id
    )
    project = "asc-certificate-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())
    docker = Docker(project, installation, args.daemon_id, executor=execute)
    image = docker.image(args.image, production=False)
    volumes: dict[str, str] = {}
    try:
        with tempfile.TemporaryDirectory(
            prefix="asc-certificate-fixture-"
        ) as directory:
            root = Path(directory).resolve()
            for index, owner in enumerate(sorted(fixtures.delivery.PROFILES)):
                case_root = root / str(index)
                case_root.mkdir(mode=0o700)
                factory = cast(
                    Callable[[Path], dict[str, Any]],
                    cast(Any, pki.fixture).__wrapped__,
                )
                material = factory(case_root)
                value, data = fixtures.prepare({**material, "root": case_root}, owner)
                value["installation_id"] = installation
                status_role = fixtures.delivery.PROFILES[owner][0]
                for role in [*data, status_role]:
                    volumes[role] = docker.volume(role)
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
                        volumes=[
                            (volumes[role], role, "/var/lib/aelev-material", False)
                        ],
                        initialize_root=True,
                    )
                    if role in data:
                        docker.task(
                            image_id=image,
                            module="advance_screening.installation_material",
                            arguments=["seed", "--root", "/var/lib/aelev-material"],
                            volumes=[
                                (volumes[role], role, "/var/lib/aelev-material", False)
                            ],
                            payload=encode(
                                bundle(installation, role, data[role]["before"])
                            ),
                        )
                command = [
                    "run",
                    "--rm",
                    "--interactive",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
                    "--network",
                    "none",
                    "--user",
                    "10001:10001",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "32",
                ]
                for role in [*data, status_role]:
                    command += [
                        "--mount",
                        "type=volume,source="
                        + volumes[role]
                        + ",target=/var/lib/aelev-renewal/"
                        + role
                        + ",volume-nocopy",
                    ]
                command += ["--entrypoint", "python", image]
                if args.diagnostic:
                    command += [
                        "-c",
                        "import json,sys;from advance_screening."
                        "installation_certificate_delivery import run;"
                        "print(json.dumps(run(json.load(sys.stdin))))",
                    ]
                else:
                    command.append("/opt/aelev/certificate-delivery.py")
                value["report"]["checked_at"] = time.time()
                first = json.loads(execute(command, encode(value)))
                assert first["code"] == "CERTIFICATE_DELIVERY_VERIFIED"
                assert json.loads(execute(command, encode(value))) == first
                negative = copy.deepcopy(value)
                negative["report"].update(healthy=False, checked_at=time.time())
                negative["certificates"] = []
                assert (
                    json.loads(execute(command, encode(negative)))["certificate_sha256"]
                    == {}
                )
                for role in data:
                    verified = docker.task(
                        image_id=image,
                        module="advance_screening.installation_material",
                        arguments=["verify", "--root", "/var/lib/aelev-material"],
                        volumes=[
                            (volumes[role], role, "/var/lib/aelev-material", True)
                        ],
                        payload=encode(bundle(installation, role, data[role]["after"])),
                    )
                    assert json.loads(verified)["ready"]
    finally:
        docker.require_idle()
        for role, volume in volumes.items():
            docker.require_owned("volume", volume, role)
            assert docker.volume_consumers(volume) == []
            execute(["volume", "rm", volume])
    print(
        json.dumps(
            {
                "code": "ASC_CERTIFICATE_DELIVERY_DOCKER_VERIFIED",
                "repeat_verified": True,
                "revocation_report_verified": True,
                "keys_and_trust_preserved": True,
                "fixture_removed": True,
                "working_volumes_mounted": False,
            }
        )
    )


if __name__ == "__main__":
    main()
