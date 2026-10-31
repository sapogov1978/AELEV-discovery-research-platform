"""Exercise the narrow Engine creator on disposable, networkless owner fixtures."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from advance_screening.installation_container_api import specification
from advance_screening.installation_docker import Docker
from advance_screening.installation_files import atomic
from advance_screening.json_codec import encode

CREATE = """
import json,sys
from advance_screening.installation_container_api import specification,create
v=json.load(sys.stdin)
spec=specification(v['service'],v['model'],labels=v['labels'])
print(json.dumps(create(v['service']['container_name'],spec,v['project'],v['installation'])))
"""
INIT = """
import os
from pathlib import Path
p=Path('/fixture');assert not any(p.iterdir())
q=p/'qwen';q.mkdir(mode=0o755);(q/'proof').write_text('owner-fixture')
os.chmod(p,0o755)
"""
HEALTH = [
    "CMD",
    "python",
    "-I",
    "-S",
    "-c",
    "from pathlib import Path;"
    "assert Path('/run/qwen/proof').read_text()=='owner-fixture'",
]


def prove(root: Path, endpoint: str, image: str) -> dict[str, Any]:
    if (
        root.exists()
        or not root.is_absolute()
        or any(path.is_symlink() for path in (root, *root.parents))
        or not endpoint.startswith("unix:///")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("FRESH_LOCAL_PROOF_REQUIRED")
    root.mkdir(parents=True, mode=0o700)

    def execute(arguments: Sequence[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            ["docker", "--host", endpoint, *arguments],
            input=payload,
            capture_output=True,
            timeout=180,
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    project = "asc-activation-proof-" + uuid.uuid4().hex[:10]
    installation = str(uuid.uuid4())
    generation = uuid.uuid4().hex * 2
    daemon = json.loads(execute(["info", "--format", "{{json .}} "]))["ID"]
    docker = Docker(project, installation, daemon, executor=execute)
    volume = docker.volume("client-fixture")
    labels = {
        **docker.labels("advance-screening-worker"),
        "io.aelev.deployment": generation,
        "com.docker.compose.project": project,
        "com.docker.compose.service": "advance-screening-worker",
    }
    atomic(
        root / "selection.json",
        encode(
            {
                "project": project,
                "installation_id": installation,
                "image": image,
                "daemon_id": daemon,
                "volume": volume,
            }
        ),
    )
    base = [
        "run",
        "--rm",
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
    ]
    execute(
        [
            *base,
            "--name",
            project + "-initialize",
            "--user",
            "0:0",
            "--mount",
            "type=volume,source=" + volume + ",target=/fixture",
            "--entrypoint",
            "python",
            image,
            "-I",
            "-S",
            "-c",
            INIT,
        ]
    )
    service: dict[str, Any] = {
        "image": image,
        "container_name": project + "-worker",
        "read_only": True,
        "restart": "no",
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "user": "10001:10001",
        "entrypoint": ["python", "-I", "-S", "-c"],
        "command": ["import time;time.sleep(600)"],
        "network_mode": "none",
        "mem_limit": "67108864",
        "pids_limit": 16,
        "stop_grace_period": "5s",
        "healthcheck": {
            "test": HEALTH,
            "interval": "1s",
            "timeout": "2s",
            "retries": 3,
        },
        "volumes": [
            {
                "type": "volume",
                "source": "client",
                "target": "/run/qwen",
                "read_only": True,
                "volume": {"subpath": "qwen"},
            }
        ],
    }
    model = {"volumes": {"client": {"name": volume, "external": True}}, "networks": {}}
    request = {
        "service": service,
        "model": model,
        "labels": labels,
        "project": project,
        "installation": installation,
    }
    created = json.loads(
        execute(
            [
                *base,
                "-i",
                "--name",
                project + "-operator",
                "--user",
                "0:0",
                "--mount",
                "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                "--entrypoint",
                "python",
                image,
                "-c",
                CREATE,
            ],
            encode(request),
        )
    )
    identifier = created["Id"]
    if re.fullmatch(r"[a-f0-9]{64}", identifier) is None:
        raise ValueError("ASC_ACTIVATION_PROOF_ID_INVALID")
    docker.first_start(identifier, "worker", image, generation)
    ready: dict[str, Any] = {}
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready = docker.inspect("container", identifier) or {}
        if ready.get("State", {}).get("Health", {}).get("Status") == "healthy":
            break
        time.sleep(0.5)
    assert ready["State"]["Health"]["Status"] == "healthy"
    assert ready["Config"]["Healthcheck"]["Test"] == HEALTH
    assert ready["RestartCount"] == 0
    assert ready["HostConfig"]["RestartPolicy"] == {
        "Name": "no",
        "MaximumRetryCount": 0,
    }
    assert ready["HostConfig"]["NetworkMode"] == "none"
    assert ready["HostConfig"]["ReadonlyRootfs"] is True
    assert len(ready["Mounts"]) == 1 and ready["Mounts"][0]["RW"] is False
    assert ready["HostConfig"]["Mounts"][0]["VolumeOptions"]["Subpath"] == "qwen"
    expected_host = specification(service, model, labels=labels)["HostConfig"]
    mismatched = [
        key
        for key, value in expected_host.items()
        if key not in {"Mounts", "NetworkMode", "PortBindings"}
        and (
            (ready["HostConfig"].get(key) or {})
            if key == "Tmpfs"
            else ready["HostConfig"].get(key)
        )
        != value
    ]
    assert not mismatched, mismatched
    try:
        docker.first_start(identifier, "worker", image, generation)
    except ValueError as error:
        assert str(error) == "ASC_INSTALL_ACTIVATION_FIRST_START_UNCONFIRMED"
    else:
        raise AssertionError("running container accepted as first start")
    report = {
        "owner": "advance-screening",
        "schema_version": 1,
        "project": project,
        "installation_id": installation,
        "image": image,
        "container_id": identifier,
        "exec_healthcheck_preserved": True,
        "subpath_read_only": True,
        "running_first_start_rejected": True,
        "networks_created": 0,
        "working_runtime_targeted": False,
        "peer_connection_verified": False,
        "installation_ready": False,
        "queue_resumed": False,
    }
    atomic(root / "result.json", encode(report))
    # Exact fresh fixture only; never force removal or act on canonical resources.
    current = docker.inspect("container", identifier)
    assert current and current["Image"] == image
    assert all(current["Config"]["Labels"].get(k) == v for k, v in labels.items())
    execute(["container", "stop", "--time", "5", identifier])
    execute(["container", "rm", identifier])
    assert not docker.volume_consumers(volume)
    meta = docker.inspect("volume", volume)
    assert meta and meta["Labels"]["io.aelev.installation"] == installation
    execute(["volume", "rm", volume])
    report["fixtures_removed"] = True
    atomic(root / "cleanup.json", encode(report))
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
