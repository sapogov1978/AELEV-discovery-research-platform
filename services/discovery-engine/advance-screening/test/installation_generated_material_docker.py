"""Opt-in isolated Docker proof of generated material archival and protection."""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from advance_screening.installation_docker import Docker
from advance_screening.installation_generated_material import ROLE, TARGET, stage
from advance_screening.installation_material import FILES
from advance_screening.json_codec import encode


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--docker-host", required=True)
    parser.add_argument("--daemon-id", required=True)
    arguments = parser.parse_args()
    cli = ["docker", "--host", arguments.docker_host]

    def execute(command: Any, payload: bytes | None = None) -> bytes:
        result = subprocess.run([*cli, *command], input=payload, capture_output=True)
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    assert (
        json.loads(execute(["info", "--format", "{{json .}} "]))["ID"]
        == arguments.daemon_id
    )
    project = "asc-generated-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())
    docker = Docker(project, installation, arguments.daemon_id, executor=execute)
    image = docker.image(arguments.image, production=False)
    volume = docker.volume(ROLE)
    consumer: str | None = None
    try:
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=("initialize", "--root", TARGET, "--role", ROLE),
            volumes=((volume, ROLE, TARGET, False),),
            initialize_root=True,
        )
        previous = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": installation,
            "role": ROLE,
            "files": {
                name: base64.b64encode(("previous generated " + name).encode()).decode()
                for name in FILES[ROLE]
            },
        }
        wanted = {
            **previous,
            "files": {
                name: base64.b64encode(("new generated " + name).encode()).decode()
                for name in FILES[ROLE]
            },
        }
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=("seed", "--root", TARGET),
            payload=encode(previous),
            volumes=((volume, ROLE, TARGET, False),),
        )
        with tempfile.TemporaryDirectory(prefix="asc-generated-proof-") as temporary:
            root = Path(temporary).resolve()
            stage(docker, root, image, encode(wanted))
            archive = root / "generated-originals" / ROLE
            assert json.loads((archive / "previous.json").read_bytes()) == previous
            before = {path.name: path.read_bytes() for path in archive.iterdir()}
            stage(docker, root, image, encode(wanted))
            assert before == {
                path.name: path.read_bytes() for path in archive.iterdir()
            }
            raw = docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=("verify", "--root", TARGET),
                payload=encode(wanted),
                volumes=((volume, ROLE, TARGET, True),),
            )
            assert json.loads(raw)["ready"] is True
            labels = docker.labels("fixture-consumer")
            command = [
                "create",
                "--network",
                "none",
                "--read-only",
                "--user",
                "10001:10001",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--mount",
                f"type=volume,source={volume},target=/fixture,readonly",
                "--entrypoint",
                "python",
            ]
            for key, value in labels.items():
                command += ["--label", key + "=" + value]
            consumer = execute([*command, image, "-c", "pass"]).decode().strip()
            try:
                stage(docker, root, image, encode(wanted))
            except ValueError as error:
                assert str(error) == "ASC_INSTALL_GENERATED_STAGING_IN_USE"
            else:
                raise AssertionError("a referenced generated volume was replaced")
    finally:
        if consumer is not None:
            row = docker.inspect("container", consumer)
            assert row and row["Id"] == consumer and row["Image"] == image
            assert all(
                row["Config"]["Labels"].get(key) == value
                for key, value in docker.labels("fixture-consumer").items()
            )
            assert len(row["Mounts"]) == 1
            assert row["Mounts"][0]["Name"] == volume
            assert row["Mounts"][0]["Destination"] == "/fixture"
            assert row["Mounts"][0]["RW"] is False
            assert row["State"]["Running"] is False
            execute(["container", "rm", consumer])
        docker.require_idle()
        docker.require_owned("volume", volume, ROLE)
        assert docker.volume_consumers(volume) == []
        execute(["volume", "rm", volume])
    print(
        json.dumps(
            {
                "code": "ASC_GENERATED_MATERIAL_DOCKER_CHECK_PASSED",
                "original_preserved": True,
                "repeat_preserved": True,
                "referenced_volume_rejected": True,
                "fixture_removed": True,
                "working_volumes_mounted": False,
            }
        )
    )


if __name__ == "__main__":
    main()
