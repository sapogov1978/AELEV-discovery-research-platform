"""Explicit real SPIRE proof using fresh test projects, never the working issuer."""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import uuid
from pathlib import Path
from typing import Any, cast

from test_installation_plan import public_plan

from advance_screening.installation_files import atomic
from advance_screening.installation_plan import Plan
from advance_screening.json_codec import encode


def prove(
    root: Path, endpoint: str, installer: str, runtime: str, provider: str
) -> dict[str, Any]:
    if (
        root.exists()
        or not root.is_absolute()
        or any(p.is_symlink() for p in (root, *root.parents))
        or not endpoint.startswith("unix:///")
        or any(
            re.fullmatch(r"sha256:[a-f0-9]{64}", value) is None
            for value in (installer, runtime, provider)
        )
    ):
        raise ValueError("FRESH_LOCAL_PROOF_REQUIRED")
    root.mkdir(parents=True, mode=0o700)
    base = ["docker", "--host", endpoint]

    def execute(*args: str, payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            [*base, *args], input=payload, capture_output=True, timeout=600
        )
        if result.returncode:
            # Preserve only captured safe codes, never native diagnostics/keys.
            for line in reversed(result.stderr.splitlines()):
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(value, dict):
                    continue
                value = cast(dict[str, Any], value)
                if (
                    set(value) == {"code"}
                    and isinstance(value["code"], str)
                    and re.fullmatch(
                        r"(?:ASC_INSTALL|SPIRE)_[A-Z0-9_]{1,96}", value["code"]
                    )
                ):
                    raise ValueError(value["code"])
            raise ValueError("PROOF_DOCKER_FAILED")
        return result.stdout

    def inspect(kind: str, name: str) -> dict[str, Any]:
        return json.loads(execute(kind, "inspect", name))[0]

    daemon = json.loads(execute("info", "--format", "{{json .}}"))["ID"]
    project = "asc-identity-proof-" + uuid.uuid4().hex[:12]
    document = public_plan()
    document.update(installation_id=str(uuid.uuid4()), environment="test")
    document["kafka"]["protocol"] = "SSL"
    document["control"]["project"] = project
    document["compute"]["project"] = project + "-compute"
    document["images"].update(
        installer=installer, spire_runtime=runtime, spire_operator=provider
    )
    document["spire"].update(
        project=project + "-server",
        trust_domain="identity.asc.test",
        address={"host": "spire-server", "port": 8081},
        ttl_seconds=20,
    )
    plan = Plan.model_validate(document)
    selection = {
        "plan": plan.public(),
        "daemon_id": daemon,
        "installer": installer,
        "spire_runtime": runtime,
        "spire_operator": provider,
    }
    atomic(root / "selection.json", encode(selection))
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

    def volume(name: str, labels: dict[str, str]) -> str:
        args = ["volume", "create", "--driver", "local"]
        for key, value in sorted(labels.items()):
            args += ["--label", key + "=" + value]
        created = execute(*args, name).decode().strip()
        if created != name or inspect("volume", name)["Labels"] != labels:
            raise ValueError("PROOF_RESOURCE_UNCONFIRMED")
        return name

    provider_labels = {
        "io.aelev.owner": "infrastructure-spire",
        "io.aelev.installation": plan.spire.project,
        "io.aelev.role": "installer",
    }
    server_root = volume(plan.spire.project + "_installer", provider_labels)
    own_labels = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": plan.installation_id,
        "io.aelev.project": project,
        "io.aelev.role": "operator",
    }
    operator_root = volume(project + "_operator", own_labels)
    outer = [
        "run",
        "--rm",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        "0:0",
        "--network",
        "none",
        "--memory",
        "384m",
        "--pids-limit",
        "64",
        "--tmpfs",
        "/tmp:size=32m,mode=1777",
        "--mount",
        "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
    ]
    execute(
        *outer,
        "--mount",
        "type=volume,source=" + server_root + ",target=/installation",
        provider,
        "server",
        "--project",
        plan.spire.project,
        "--daemon-id",
        daemon,
        "--host-os",
        "Linux",
        "--runtime-image",
        runtime,
        "--environment",
        "test",
        "--trust-domain",
        plan.spire.trust_domain,
        "--svid-ttl",
        "20",
        "--agent-ttl",
        "300",
        "--public-port",
        str(port),
    )
    request = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": plan.public(),
        "role": "control",
    }
    request_path = root / "request.json"
    atomic(request_path, encode(request))

    def install() -> dict[str, Any]:
        raw = execute(
            *outer,
            "--mount",
            "type=volume,source="
            + operator_root
            + ",target=/var/lib/aelev-installation",
            "--mount",
            "type=bind,source=" + str(root) + ",target=/proof,readonly",
            "--entrypoint",
            "python",
            installer,
            "-m",
            "advance_screening.installation_identity_operator",
            "--request",
            "/proof/request.json",
            "--daemon-id",
            daemon,
        )
        return json.loads(raw)

    first = install()
    agent = plan.agent_container_name("control")
    before = inspect("container", agent)
    second = install()
    after = inspect("container", agent)
    if (
        first != second
        or before["Id"] != after["Id"]
        or before["State"]["StartedAt"] != after["State"]["StartedAt"]
        or before["RestartCount"] != after["RestartCount"]
    ):
        raise ValueError("PROOF_REPEAT_CHANGED_AGENT")
    # Revocation is deliberately applied only to this fresh isolated authority.
    execute(
        *outer,
        "--mount",
        "type=volume,source=" + server_root + ",target=/installation",
        "--mount",
        "type=volume,source="
        + project
        + "_spire-control-request,target=/run/input,readonly",
        provider,
        "revoke",
        "--project",
        plan.spire.project,
        "--daemon-id",
        daemon,
        "--host-os",
        "Linux",
        "--runtime-image",
        runtime,
    )
    try:
        install()
    except ValueError as error:
        if str(error) != "ASC_INSTALL_SPIRE_OPERATOR_REVOKED":
            raise
    else:
        raise ValueError("PROOF_REVOKED_IDENTITY_REINSTALLED")
    final = inspect("container", agent)
    if (
        final["Id"] != after["Id"]
        or final["State"]["StartedAt"] != after["State"]["StartedAt"]
    ):
        raise ValueError("PROOF_REVOKED_AGENT_RESTARTED")
    report = {
        "owner": "advance-screening",
        "schema_version": 1,
        "project": project,
        "installation_id": plan.installation_id,
        "daemon_id": daemon,
        "real_spire": True,
        "control_identity_ready": first["identity_ready"],
        "repeat_same_agent_and_right": True,
        "revocation_preserved": True,
        "peer_connection_verified": False,
        "working_runtime_changed": False,
        "queue_resumed": False,
        "agent_container": final["Id"],
    }
    atomic(root / "result.json", encode(report))
    # Retain fixture state for a fresh, separately verified cleanup. A failed
    # observer must not tear down a still-live installation helper.
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--installer", required=True)
    parser.add_argument("--spire-runtime", required=True)
    parser.add_argument("--spire-operator", required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            prove(
                args.root,
                args.endpoint,
                args.installer,
                args.spire_runtime,
                args.spire_operator,
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
