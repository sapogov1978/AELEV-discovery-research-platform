"""Prove private Docker-log preservation and source-free old archive verification."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import uuid
from collections.abc import Sequence
from typing import Any

from advance_screening.installation_docker import Docker

INIT = (
    "from pathlib import Path;import os;p=Path('/fixture');"
    "os.chmod(p,0o700);os.chown(p,10001,10001)"
)
ARCHIVE = """
import json,time
from pathlib import Path
from advance_screening.installation_journal import Journal
from advance_screening.installation_state_archive import Snapshot
v=json.loads(input());s=Path('/tmp/source');s.mkdir(mode=0o700)
(s/'journal.sqlite-wal').write_bytes(b'exact-frozen-fixture-bytes')
j=Journal(Path('/fixture/status-data')/v['generation'],installation_id=v['installation'],
 role='control',project=v['project'],daemon_id=v['daemon'],public_plan={
 'owner':'advance-screening','schema_version':1,'source_role':'status-data','source_generation':v['generation']})
print(json.dumps(Snapshot(s,j,deadline=time.monotonic()+30).run()))
"""
LOGS = """
import json,time
from pathlib import Path
from advance_screening.installation_container_logs import capture
v=json.loads(input());print(json.dumps(capture(v['id'],Path('/fixture/docker-logs-1.bin'),deadline=time.monotonic()+30)))
"""
CHECK = """
import json,hashlib
from pathlib import Path
v=json.loads(input());p=Path('/fixture/docker-logs-1.bin');raw=p.read_bytes()
assert b'fixture-stdout' in raw and b'fixture-stderr' in raw
assert hashlib.sha256(raw).hexdigest()==v['sha256'] and len(raw)==v['bytes']
assert p.stat().st_mode&0o777==0o600
print(json.dumps({'preserved_after_container_removal':True}))
"""


def prove(endpoint: str, daemon: str, image: str) -> dict[str, Any]:
    if (
        not endpoint.startswith("unix:///")
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("LOCAL_IMMUTABLE_FIXTURE_REQUIRED")
    project, identity = "asc-retirement-proof-" + uuid.uuid4().hex[:10], str(
        uuid.uuid4()
    )
    command = ["docker", "--host", endpoint]

    def execute(args: Sequence[str], payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*command, *args], input=payload, capture_output=True, timeout=180
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    owner = Docker(project, identity, daemon, executor=execute)
    labels = owner.labels("retirement-fixture")
    arguments: list[str] = []
    for key, value in labels.items():
        arguments += ["--label", key + "=" + value]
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
        "256m",
        "--pids-limit",
        "64",
        "--tmpfs",
        "/tmp:size=16m,mode=1777",
        *arguments,
    ]
    volumes: list[tuple[str, str]] = []
    identifier: str | None = None

    def helper(
        volume: str,
        script: str,
        value: dict[str, Any] | None = None,
        *,
        readonly: bool = False,
        socket: bool = False,
        root: bool = False,
    ) -> bytes:
        args = [
            *base,
            "--user",
            "0:0" if root else "10001:10001",
            "--mount",
            "type=volume,source="
            + volume
            + ",target=/fixture"
            + (",readonly" if readonly else ""),
        ]
        if socket:
            args += [
                "--mount",
                "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
            ]
        if script == INIT:
            args += ["--cap-add", "CHOWN"]
        if value is not None:
            args += ["-i"]
        return execute(
            [*args, "--entrypoint", "python", image, "-c", script],
            None if value is None else json.dumps(value).encode(),
        )

    try:
        for role in ("state-backup", "retirement-fixture"):
            volume = owner.volume(role)
            volumes.append((volume, role))
            helper(
                volume,
                (
                    INIT
                    if role == "state-backup"
                    else "from pathlib import Path;Path('/fixture').chmod(0o700)"
                ),
                root=True,
            )
        backup, logs = volumes[0][0], volumes[1][0]
        generation = "a" * 64
        proof = json.loads(
            helper(
                backup,
                ARCHIVE,
                {
                    "generation": generation,
                    "installation": identity,
                    "project": project,
                    "daemon": daemon,
                },
            )
        )
        assert (
            owner.verify_state_archive(
                image_id=image,
                role="status-data",
                generation=generation,
                proof=proof,
                daemon_id=daemon,
            )
            == proof
        )
        # No /tmp/source survives that helper; the verifier mounts only the old archive.
        identifier = (
            execute(
                [
                    "create",
                    "--name",
                    project + "-old",
                    "--read-only",
                    "--network",
                    "none",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--memory",
                    "64m",
                    "--pids-limit",
                    "16",
                    *arguments,
                    "--entrypoint",
                    "python",
                    image,
                    "-I",
                    "-S",
                    "-c",
                    "import sys;print('fixture-stdout');"
                    "print('fixture-stderr',file=sys.stderr)",
                ]
            )
            .decode()
            .strip()
        )
        execute(["start", "--attach", identifier])
        old = owner.inspect("container", identifier)
        assert old and not old["State"]["Running"] and old["State"]["ExitCode"] == 0
        assert old["HostConfig"]["ReadonlyRootfs"] and not old["Mounts"]
        log_proof = json.loads(
            helper(logs, LOGS, {"id": identifier}, socket=True, root=True)
        )
        execute(["rm", identifier])
        identifier = None
        assert json.loads(helper(logs, CHECK, log_proof, readonly=True, root=True))[
            "preserved_after_container_removal"
        ]
        return {
            "project": project,
            "installation_id": identity,
            "archive_verified_without_live_source": True,
            "stdout_stderr_preserved_after_fixture_removal": True,
            "log_bytes": log_proof["bytes"],
            "working_runtime_targeted": False,
            "queue_resumed": False,
            "fixtures_removed": True,
        }
    finally:
        if identifier is not None:
            old = owner.inspect("container", identifier)
            assert old and old["Config"]["Labels"] == labels and not old["Mounts"]
            if old["State"]["Running"]:
                execute(["stop", "--time", "1", identifier])
            execute(["rm", identifier])
        for volume, role in reversed(volumes):
            owner.require_owned("volume", volume, role)
            assert not owner.volume_consumers(volume)
            execute(["volume", "rm", volume])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(prove(args.endpoint, args.daemon_id, args.image), sort_keys=True))
