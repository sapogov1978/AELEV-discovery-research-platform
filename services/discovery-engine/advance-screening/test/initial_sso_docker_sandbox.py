"""Opt-in image/UID/durable-volume proof, without a realm or working resources."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path

from advance_screening.installation_docker import Docker
from advance_screening.json_codec import encode

MODULES = (
    "installation_sso",
    "installation_sso_operator",
    "installation_journal",
    "installation_material",
    "installation_docker",
    "installation_recovery_handoff",
    "oidc_provision",
)


def execute(endpoint: str, arguments: Sequence[str], payload: bytes | None) -> bytes:
    completed = subprocess.run(
        ["docker", "--host", endpoint, *arguments],
        input=payload,
        capture_output=True,
        check=False,
        timeout=180,
    )
    if completed.returncode:
        raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
    return completed.stdout


def prove(image: str, daemon_id: str, endpoint: str) -> dict[str, object]:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("ASC_INSTALL_SANDBOX_IMAGE_INVALID")
    installation = str(uuid.uuid4())
    project = "sso-proof-" + uuid.uuid4().hex[:12]

    def command(arguments: Sequence[str], payload: bytes | None) -> bytes:
        return execute(endpoint, arguments, payload)

    docker = Docker(project, installation, daemon_id, executor=command)
    description = docker.inspect("image", image)
    if (
        description is None
        or description.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.sso-initialization")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_SANDBOX_IMAGE_INVALID")
    source = Path(__file__).resolve().parents[1] / "src" / "advance_screening"
    expected = {
        name: hashlib.sha256((source / (name + ".py")).read_bytes()).hexdigest()
        for name in MODULES
    }
    volume = docker.resource_name("sso-state")
    if docker.inspect("volume", volume) is not None:
        raise ValueError("ASC_INSTALL_SANDBOX_TARGET_EXISTS")
    docker.volume("sso-state")
    try:
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=[
                "initialize",
                "--root",
                "/var/lib/aelev-sso-state",
                "--role",
                "sso-state",
            ],
            volumes=[(volume, "sso-state", "/var/lib/aelev-sso-state", False)],
            initialize_root=True,
        )
        program = """
import hashlib, json, os
from pathlib import Path
from advance_screening.installation_journal import Journal
from advance_screening.installation_files import atomic
from advance_screening.json_codec import encode
root = Path("/var/lib/aelev-sso-state")
"""
        program += "expected = " + repr(expected) + "\n"
        program += (
            "installation = "
            + repr(installation)
            + "\nproject = "
            + repr(project)
            + "\ndaemon = "
            + repr(daemon_id)
            + "\n"
        )
        program += """
assert os.getuid() == 10001 and root.stat().st_uid == 10001
source = Path("/opt/aelev/src/advance_screening")
actual = {name: hashlib.sha256((source/(name+".py")).read_bytes()).hexdigest()
          for name in expected}
assert actual == expected
log = Journal(root, installation_id=installation, role="control", project=project,
              daemon_id=daemon, public_plan={"owner":"advance-screening",
              "schema_version":1,"fixture":"uid-volume"})
with log.exclusive():
    log.perform("sso-role",
                apply=lambda _: atomic(root/"fixture.json", b'{"ready":true}'),
                verify=lambda: (root/"fixture.json").is_file(), repeat_safe=False)
print(json.dumps({"uid":os.getuid(),"journal_sha256":hashlib.sha256(log.path.read_bytes()).hexdigest(),
                  "source_sha256":hashlib.sha256(encode(actual)).hexdigest(),"events":len(log.records)}))
"""
        reports: list[dict[str, object]] = []
        for _ in range(2):
            raw = command(
                [
                    "run",
                    "--rm",
                    "--read-only",
                    "--network",
                    "none",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--user",
                    "10001:10001",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "64",
                    "--log-driver",
                    "none",
                    "--mount",
                    "type=volume,source=" + volume + ",target=/var/lib/aelev-sso-state",
                    "--entrypoint",
                    "python",
                    "-i",
                    image,
                    "-",
                ],
                program.encode(),
            )
            reports.append(json.loads(raw))
        if reports[0] != reports[1] or reports[0]["events"] != 2:
            raise ValueError("ASC_INSTALL_SANDBOX_REPLAY_CHANGED")
        return {
            "image": image,
            "uid": 10001,
            "persistent_replay_unchanged": True,
            "source_sha256": hashlib.sha256(encode(expected)).hexdigest(),
            "working_resources_changed": False,
            "provider_provisioned": False,
        }
    finally:
        docker.require_owned("volume", volume, "sso-state")
        consumers = command(
            ["ps", "--all", "--filter", "volume=" + volume, "--format", "{{.ID}}"], None
        )
        if consumers.strip():
            raise ValueError("ASC_INSTALL_SANDBOX_VOLUME_BUSY")
        command(["volume", "rm", volume], None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--endpoint", required=True)
    arguments = parser.parse_args()
    print(
        json.dumps(
            prove(arguments.image, arguments.daemon_id, arguments.endpoint),
            sort_keys=True,
        )
    )
