"""Real Engine start/repeat proof; artificial process, no model, data or network."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from advance_screening import installation_compute_runtime as runtime
from advance_screening import installation_container_api as api
from advance_screening.installation_docker import Docker
from advance_screening.json_codec import encode


def prove(root: Path, endpoint: str, image: str) -> dict[str, Any]:
    if root.exists() or not endpoint.startswith("unix:///"):
        raise ValueError("FRESH_LOCAL_FIXTURE_REQUIRED")
    root.mkdir(mode=0o700, parents=True)
    os.chown(root, os.getuid(), os.getgid())
    project = "asc-compute-proof-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())

    def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
        result = subprocess.run(
            ["docker", "--host", endpoint, *arguments],
            input=payload,
            capture_output=True,
            timeout=60,
        )
        if result.returncode:
            # Do not copy daemon bodies into the public report.
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    info = json.loads(execute(["info", "--format", "{{json .}}"], None))
    docker = Docker(project, installation, info["ID"], executor=execute)
    image = docker.json("image", "inspect", image, "--format", "{{json .}}")["Id"]
    name = project + "-runtime"
    labels = docker.labels(runtime.SERVICE)
    # This is intentionally NOT the production model recipe. It proves actual
    # Docker defaults and the journal protocol without opening any connection.
    service = {
        "image": image,
        "container_name": name,
        "labels": labels,
        "entrypoint": ["python"],
        "command": ["-c", "import time; time.sleep(120)"],
        "user": "10001:10001",
        "read_only": True,
        "network_mode": "none",
        "restart": "on-failure:3",
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "tmpfs": ["/tmp:size=16m,mode=1777"],
        "mem_limit": 64 * 1024**2,
        "pids_limit": 16,
        "stop_grace_period": "5s",
        "healthcheck": {
            "test": ["CMD", "python", "-S", "-c", "pass"],
            "interval": "30s",
            "timeout": "5s",
            "retries": 3,
        },
    }
    recipe = {
        "name": project,
        "services": {runtime.SERVICE: service},
        "volumes": {},
        "networks": {},
    }
    path = root / "compute.compose.json"
    path.write_bytes(encode(recipe))
    path.chmod(0o600)
    original = api.Connection

    class Local(original):
        def connect(self) -> None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect(endpoint.removeprefix("unix://"))

    api.Connection = Local
    try:
        first = runtime.start(docker, info["ID"], root, recipe, "a" * 64)
        second = runtime.start(docker, info["ID"], root, recipe, "a" * 64)
        value = docker.inspect("container", name)
        if first != second or value is None or value["RestartCount"] != 0:
            raise ValueError("COMPUTE_FIXTURE_REPEAT_CHANGED")
        report = {
            "proof": "real-engine-artificial-process-no-model",
            "daemon_id": info["ID"],
            "project": project,
            "image": image,
            "container_id": first["id"],
            "same_object_on_repeat": True,
            "native_restart_count": value["RestartCount"],
            "model_ready": False,
            "production_roles_touched": False,
            "volumes_created": False,
            "networks_created": False,
        }
    finally:
        api.Connection = original
        value = docker.inspect("container", name)
        if value is not None:
            if (
                value["Name"] != "/" + name
                or value["Image"] != image
                or any(value["Config"]["Labels"].get(k) != v for k, v in labels.items())
            ):
                raise ValueError("COMPUTE_FIXTURE_CLEANUP_SCOPE_CHANGED")
            execute(["container", "stop", "--time", "5", value["Id"]], None)
            execute(["container", "rm", value["Id"]], None)
    report["fixture_removed"] = docker.inspect("container", name) is None
    (root / "result.json").write_bytes(encode(report))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.root, args.endpoint, args.image), sort_keys=True))


if __name__ == "__main__":
    main()
