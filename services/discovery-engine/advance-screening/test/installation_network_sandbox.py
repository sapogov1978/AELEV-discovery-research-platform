"""Opt-in real create on one verified existing own bridge, without new networks."""

from __future__ import annotations

import argparse
import json
import subprocess
import uuid
from typing import Any

from advance_screening import installation_container_api as api
from advance_screening.events import object_value
from advance_screening.installation_networks import metadata


def command(*arguments: str) -> bytes:
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, timeout=30, check=False
    )
    if result.returncode:
        raise ValueError("ASC_NETWORK_SANDBOX_DOCKER_UNCONFIRMED")
    return result.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", required=True)
    parser.add_argument("--network-project", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    network = metadata(json.loads(command("network", "inspect", args.network))[0])
    if (
        network["Name"] != args.network
        or network["Labels"].get("com.docker.compose.project") != args.network_project
        or network["Labels"].get("com.docker.compose.network")
        != "advance-screening-operator"
    ):
        raise ValueError("ASC_NETWORK_SANDBOX_FOREIGN_NETWORK")
    token = uuid.uuid4().hex[:12]
    project = "asc-network-check-" + token
    installation = str(uuid.uuid4())
    name = project + "-worker"
    labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": installation,
        "io.aelev.project": project,
        "io.aelev.role": "network-test",
        "com.docker.compose.project": project,
        "com.docker.compose.service": "advance-screening-worker",
    }
    image = json.loads(command("image", "inspect", args.image))[0]
    if image["Id"] != args.image or image["Config"].get("Volumes"):
        raise ValueError("ASC_NETWORK_SANDBOX_IMAGE_INVALID")
    expected_labels = {**object_value(image["Config"].get("Labels") or {}), **labels}
    spec: dict[str, Any] = {
        "Image": args.image,
        "Entrypoint": ["python", "-S", "-c", "pass"],
        "Cmd": [],
        "Labels": labels,
        "User": "10001:10001",
        "HostConfig": {
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "NetworkMode": args.network,
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "Memory": 64 * 1024**2,
            "PidsLimit": 16,
            "Mounts": [],
        },
        "NetworkingConfig": {
            "EndpointsConfig": {
                args.network: {"NetworkID": network["Id"], "Aliases": [name]}
            }
        },
    }
    before = metadata(json.loads(command("network", "inspect", args.network))[0])
    if before != network:
        raise ValueError("ASC_NETWORK_SANDBOX_NETWORK_CHANGED")
    result = api.create(
        name,
        spec,
        project,
        installation,
        preserved_networks={args.network: network["Id"]},
    )
    identifier = result["Id"]
    command("container", "start", identifier)
    if command("container", "wait", identifier).strip() != b"0":
        raise ValueError("ASC_NETWORK_SANDBOX_PROCESS_FAILED")
    current = json.loads(command("container", "inspect", identifier))[0]
    if (
        current["Id"] != identifier
        or current["Image"] != args.image
        or current["Name"] != "/" + name
        or current["Config"]["Labels"] != expected_labels
        or current["State"]["Running"] is not False
        or current["State"]["ExitCode"] != 0
        or current["Mounts"]
        or current["NetworkSettings"]["Networks"][args.network]["NetworkID"]
        != network["Id"]
    ):
        raise ValueError("ASC_NETWORK_SANDBOX_RESULT_UNCONFIRMED_PRESERVED")
    after = metadata(json.loads(command("network", "inspect", args.network))[0])
    if after != network:
        raise ValueError("ASC_NETWORK_SANDBOX_NETWORK_CHANGED")
    # Only this exact successful empty test shell; no volumes, network or image.
    command("container", "rm", identifier)
    print(
        json.dumps(
            {
                "ready": True,
                "container_removed": identifier,
                "network_id": network["Id"],
                "network_unchanged": True,
            }
        )
    )


if __name__ == "__main__":
    main()
