"""Describe an isolated owned keystore through the actual read-only Docker task."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from installation_egress_delivery_sandbox import credentials

from advance_screening.installation_docker import Docker
from advance_screening.installation_egress_delivery import bundle
from advance_screening.json_codec import encode


def run(endpoint: str, daemon: str, image: str) -> dict[str, Any]:
    def execute(arguments: Any, payload: bytes | None) -> bytes:
        result = subprocess.run(
            ["docker", "--host", endpoint, *arguments],
            input=payload,
            capture_output=True,
            check=False,
            timeout=180,
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    installation = str(uuid.uuid4())
    project = "asc-egress-binding-proof-" + uuid.uuid4().hex[:12]
    docker = Docker(project, installation, daemon, executor=execute)
    identity = "spiffe://fixture.local/" + project
    volume = docker.volume("egress")
    try:
        with tempfile.TemporaryDirectory(prefix="asc-binding-proof-") as directory:
            root = Path(directory).resolve()
            credentials(root, identity)
            files = {
                name: (root / "client" / name).read_bytes()
                for name in ("ca.crt", "client.crt", "client.key")
            }
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=[
                    "initialize",
                    "--root",
                    "/var/lib/aelev-material",
                    "--role",
                    "egress",
                ],
                volumes=[(volume, "egress", "/var/lib/aelev-material", False)],
                initialize_root=True,
            )
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=["seed", "--root", "/var/lib/aelev-material"],
                volumes=[(volume, "egress", "/var/lib/aelev-material", False)],
                payload=encode(bundle(installation, "egress", files)),
            )
            expected = {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": installation,
                "code": "ASC_INSTALL_EGRESS_BINDING_VERIFIED",
                "identity": identity,
                "ca_sha256": hashlib.sha256(files["ca.crt"]).hexdigest(),
            }
            for _ in range(2):
                described = json.loads(
                    docker.task(
                        image_id=image,
                        module="advance_screening.installation_egress_delivery",
                        arguments=["--describe", "--installation-id", installation],
                        volumes=[(volume, "egress", "/var/lib/aelev-egress", True)],
                    )
                )
                assert described == expected
            checked = json.loads(
                docker.task(
                    image_id=image,
                    module="advance_screening.installation_material",
                    arguments=["verify", "--root", "/var/lib/aelev-material"],
                    volumes=[(volume, "egress", "/var/lib/aelev-material", True)],
                    payload=encode(bundle(installation, "egress", files)),
                )
            )
            assert checked["ready"] is True
            return {
                "read_only_description_verified": True,
                "all_keystore_bytes_preserved": True,
                "repeat_verified": True,
                "working_runtime_targeted": False,
                "renewal_executed": False,
                "timer_changed": False,
                "queue_resumed": False,
            }
    finally:
        docker.require_owned("volume", volume, "egress")
        assert not docker.volume_consumers(volume)
        execute(["volume", "rm", volume], None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.endpoint, args.daemon_id, args.image_id), sort_keys=True))
