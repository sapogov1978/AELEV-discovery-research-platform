"""Prove the generated client's subpath and nested read-only mount in Docker."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from test_installation_plan import public_plan

from advance_screening.installation_docker import Docker
from advance_screening.installation_files import atomic
from advance_screening.installation_identity_client import configure_client
from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import artifacts
from advance_screening.json_codec import encode

READER = """
import json
from pathlib import Path
from advance_screening.qwen import ModelClient
from advance_screening.model_runtime import ModelUnavailable
root=Path('/run/qwen')
value=json.loads((root/'connection.json').read_bytes())
assert value['identity_source']=='spire-file-v1'
assert (root/'svid').is_dir()
assert not (root/'owner.json').exists()
options={line.split()[4]:line.split()[5].split(',')
         for line in Path('/proc/self/mountinfo').read_text().splitlines()}
assert 'ro' in options['/run/qwen'] and 'ro' in options['/run/qwen/svid']
try:
    ModelClient(root,value['model_digest']).host_status('fixture-engine')
except ModelUnavailable as error:
    assert str(error)=='ASC_QWEN_SPIRE_IDENTITY_NOT_READY'
else:
    raise AssertionError('empty SVID accepted')
print(json.dumps({'descriptor_visible':True,'nested_svid_visible':True,'both_mounts_read_only':True,'empty_svid_rejected':True}))
"""


def prove(root: Path, endpoint: str, image: str) -> dict[str, Any]:
    if (
        root.exists()
        or not root.is_absolute()
        or any(p.is_symlink() for p in (root, *root.parents))
        or not endpoint.startswith("unix:///")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("FRESH_LOCAL_PROOF_REQUIRED")
    root.mkdir(parents=True, mode=0o700)
    base = ["docker", "--host", endpoint]

    def execute(arguments: Sequence[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*base, *arguments], input=payload, capture_output=True, timeout=180
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    daemon = json.loads(execute(["info", "--format", "{{json .}}"]))["ID"]
    public = public_plan()
    public["installation_id"] = str(uuid.uuid4())
    public["control"]["project"] = "asc-client-mount-" + uuid.uuid4().hex[:12]
    public["images"]["installer"] = image
    plan = Plan.model_validate(public)
    docker = Docker(
        plan.control.project, plan.installation_id, daemon, executor=execute
    )
    atomic(
        root / "selection.json",
        encode({"plan": plan.public(), "image": image, "daemon_id": daemon}),
    )
    first = configure_client(plan, docker, image)
    second = configure_client(plan, docker, image)
    assert first == second
    placeholder = docker.volume("svid-fixture")
    execute(
        [
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "CHOWN",
            "--user",
            "0:0",
            "--memory",
            "32m",
            "--pids-limit",
            "16",
            "--mount",
            "type=volume,source=" + placeholder + ",target=/fixture",
            "--entrypoint",
            "python",
            image,
            "-I",
            "-S",
            "-c",
            "import os;from pathlib import Path;p=Path('/fixture');"
            "assert not any(p.iterdir());os.chmod(p,0o700);"
            "os.chown(p,10001,10001)",
        ]
    )
    files, _ = artifacts(plan)
    canonical = json.loads(files["control.compose.json"])
    mounts = [
        m
        for m in canonical["services"]["advance-screening-worker"]["volumes"]
        if m["target"] in {"/run/qwen", "/run/qwen/svid"}
    ]
    assert len(mounts) == 2
    volumes = {m["source"]: dict(canonical["volumes"][m["source"]]) for m in mounts}
    # Only the test's external SVID source is empty/faked. Destination, subpath
    # and read-only options are the actual canonical worker definition.
    for m in mounts:
        if m["target"] == "/run/qwen/svid":
            volumes[m["source"]]["name"] = placeholder
    model = {
        "name": plan.control.project,
        "services": {
            "client-reader": {
                "image": image,
                "entrypoint": ["python", "-c", READER],
                "user": "10001:10001",
                "read_only": True,
                "network_mode": "none",
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "mem_limit": "256m",
                "pids_limit": 32,
                "volumes": mounts,
                "labels": docker.labels("client-reader"),
            }
        },
        "volumes": volumes,
    }
    atomic(root / "compose.json", encode(model))
    response = json.loads(
        execute(
            [
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                plan.control.project,
                "-f",
                str(root / "compose.json"),
                "run",
                "--rm",
                "--no-deps",
                "--name",
                plan.control.project + "-reader",
                "client-reader",
            ]
        )
    )
    assert response == {
        "descriptor_visible": True,
        "nested_svid_visible": True,
        "both_mounts_read_only": True,
        "empty_svid_rejected": True,
    }
    assert not execute(
        [
            "network",
            "ls",
            "--filter",
            "label=com.docker.compose.project=" + plan.control.project,
            "--format",
            "{{.ID}}",
        ]
    ).strip()
    report = {
        **response,
        "owner": "advance-screening",
        "schema_version": 1,
        "project": plan.control.project,
        "installation_id": plan.installation_id,
        "image": image,
        "configuration_repeat_same": True,
        "real_spire": False,
        "peer_connection_verified": False,
        "working_runtime_targeted": False,
        "queue_resumed": False,
        "networks_created": 0,
    }
    atomic(root / "result.json", encode(report))
    for role in ("spire-control-plan", "qwen-client", "svid-fixture"):
        name = docker.resource_name(role)
        current = docker.require_owned("volume", name, role)
        if (
            docker.volume_consumers(name)
            or current.get("Driver") != "local"
            or current.get("Options") not in (None, {})
        ):
            raise ValueError("PROOF_CLEANUP_SCOPE_UNCONFIRMED")
    for role in ("spire-control-plan", "qwen-client", "svid-fixture"):
        name = docker.resource_name(role)
        docker.require_owned("volume", name, role)
        if docker.volume_consumers(name):
            raise ValueError("PROOF_CLEANUP_SCOPE_UNCONFIRMED")
        execute(["volume", "rm", name])
    atomic(
        root / "cleanup.json",
        encode({"removed_test_volumes": 3, "working_data_removed": False}),
    )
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
