"""Opt-in public-artifact pairing; no provider source or working state mounts."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import platform
import re
import socket
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

import pytest
from test_installation_plan import public_plan

from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import parameters, prepare

INSTALLER = os.environ.get("AELEV_ASC_IDENTITY_IMPORT_INSTALLER_IMAGE", "")
RUNTIME = os.environ.get("AELEV_ASC_SPIRE_TEST_RUNTIME_IMAGE", "")
OPERATOR = os.environ.get("AELEV_ASC_SPIRE_TEST_OPERATOR_IMAGE", "")
pytestmark = pytest.mark.skipif(
    not all((INSTALLER, RUNTIME, OPERATOR)) or platform.system() != "Darwin",
    reason="Explicit public artifacts and isolated Mac Docker Desktop required",
)


@pytest.mark.parametrize(
    "https_source", [False, True], ids=["private-input", "deferred-https"]
)
def test_import_uses_private_input_and_no_local_provider(
    tmp_path: Path, https_source: bool
) -> None:
    prefix = "asc-import-" + uuid.uuid4().hex[:12]
    installation = str(uuid.uuid4())
    provider = prefix + "-source"
    control = prefix + "-control"
    projects: list[tuple[str, str]] = [(provider, "infrastructure-spire")]
    networks: list[str] = []
    operator_volume = control + "_operator"

    def docker(*args: str, payload: bytes | None = None) -> bytes:
        result = subprocess.run(
            ["docker", *args],
            input=payload,
            capture_output=True,
            timeout=240,
            check=False,
        )
        if result.returncode:
            codes = re.findall(rb"(?:ASC_INSTALL|SPIRE)_[A-Z0-9_]{1,96}", result.stderr)
            # Only native Docker startup errors may be shown. Application
            # stderr is never echoed, and the private package exists only on stdin.
            system = next(
                (
                    line[:300].decode(errors="replace")
                    for line in result.stderr.splitlines()
                    if line.startswith((b"docker:", b"Error response from daemon:"))
                ),
                "",
            )
            raise RuntimeError(
                "ASC_IDENTITY_TEST_FAILED EXIT_"
                + str(result.returncode)
                + " COMMAND_"
                + args[0]
                + " "
                + b" ".join(codes[-3:]).decode()
                + (" " + system if not codes else "")
            )
        return result.stdout

    def volume(name: str, owner: str, project: str, role: str) -> None:
        if docker("volume", "ls", "-q", "--filter", "name=^" + name + "$").strip():
            raise RuntimeError("ASC_IDENTITY_TEST_EXISTING_VOLUME")
        docker(
            "volume",
            "create",
            "--label",
            "io.aelev.owner=" + owner,
            "--label",
            "io.aelev.installation="
            + (installation if owner == "advance-screening" else project),
            "--label",
            "io.aelev.project=" + project,
            "--label",
            "io.aelev.role=" + role,
            name,
        )

    def provider_task(
        action: str, *, initial: bool = False, extra: tuple[str, ...] = ()
    ) -> bytes:
        return docker(
            "run",
            "--rm",
            "--user",
            "0:0",
            "--read-only",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "384m",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/tmp:size=16m,mode=1777",
            "--label",
            "io.aelev.owner=infrastructure-spire",
            "--label",
            "io.aelev.installation=" + provider,
            "--label",
            "io.aelev.role=operator-installer",
            "--mount",
            "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
            "--mount",
            "type=volume,source=" + provider + "_installer,target=/installation",
            *(
                [
                    "--mount",
                    "type=bind,source=" + str(tmp_path) + ",target=/run/input,readonly",
                ]
                if initial
                else []
            ),
            OPERATOR,
            action,
            "--project",
            provider,
            "--runtime-image",
            RUNTIME,
            "--daemon-id",
            daemon,
            "--host-os",
            "Darwin",
            *extra,
        )

    daemon = docker("info", "--format", "{{.ID}}").decode().strip()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    raw = public_plan()
    raw.update(installation_id=installation, environment="test")
    raw["control"]["project"] = control
    raw["compute"]["project"] = prefix + "-compute"
    if https_source:
        raw["compute"]["node_id"] = str(uuid.uuid4())
    raw["kafka"]["protocol"] = "SSL"
    raw["spire"] = {
        "project": prefix + "-absent",
        "trust_domain": "test.example",
        "address": {"host": "host.docker.internal", "port": port},
        "ttl_seconds": 20,
    }
    raw["images"].update(
        installer=INSTALLER, spire_runtime=RUNTIME, spire_operator=OPERATOR
    )
    plan = Plan.model_validate(raw)
    agent = plan.agent_project("compute")
    projects += [(agent, "infrastructure-spire"), (control, "advance-screening")]
    prepare(parameters(plan), tmp_path / "requests")
    (tmp_path / "request.json").write_bytes(
        (tmp_path / "requests/compute/request.json").read_bytes()
    )

    try:
        used: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        ids = docker("network", "ls", "-q").decode().splitlines()
        rows: list[dict[str, Any]] = json.loads(docker("network", "inspect", *ids))
        for item in rows:
            ipam: dict[str, Any] = item.get("IPAM") or {}
            configs: list[dict[str, Any]] = ipam.get("Config") or []
            for config in configs:
                if config.get("Subnet"):
                    used.append(ipaddress.ip_network(config["Subnet"], strict=False))
        candidates = (
            s
            for s in ipaddress.ip_network("10.254.0.0/16").subnets(new_prefix=24)
            if not any(s.overlaps(other) for other in used)
        )
        # Exact disposable provider networks, not a change to the daemon pool.
        for project, name, logical in (
            (provider, provider + "-access", "spire-access"),
            (agent, agent + "_default", "default"),
        ):
            docker(
                "network",
                "create",
                "--subnet",
                str(next(candidates)),
                "--label",
                "io.aelev.owner=infrastructure-spire",
                "--label",
                "io.aelev.installation=" + project,
                "--label",
                "io.aelev.role=access",
                "--label",
                "com.docker.compose.project=" + project,
                "--label",
                "com.docker.compose.network=" + logical,
                name,
            )
            networks.append(name)
        volume(provider + "_installer", "infrastructure-spire", provider, "installer")
        volume(operator_volume, "advance-screening", control, "operator")
        provider_task(
            "server",
            extra=(
                "--environment",
                "test",
                "--trust-domain",
                "test.example",
                "--public-port",
                str(port),
                "--svid-ttl",
                "20",
            ),
        )
        if https_source:
            from advance_screening.installation_bootstrap_channel import Exchange
            from advance_screening.installation_bootstrap_https import Server, fetch
            from advance_screening.installation_bootstrap_source import Source
            from advance_screening.installation_docker import Docker
            from advance_screening.installation_pki import authority, leaf

            source_plan = Plan.model_validate(
                {
                    **plan.public(),
                    "spire": {**plan.public()["spire"], "project": provider},
                }
            )

            def execute(args: Any, payload: bytes | None) -> bytes:
                try:
                    return docker(*args, payload=payload)
                except RuntimeError:
                    # Match the public Docker adapter's safe error boundary.
                    raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED") from None

            selected = Docker(
                control,
                installation,
                daemon,
                executor=execute,
            )
            source_project = (
                "asc-bootstrap-"
                + hashlib.sha256(
                    (installation + ":" + str(plan.compute.node_id)).encode()
                ).hexdigest()[:32]
            )
            projects.append((source_project, "advance-screening"))
            source = Source(source_plan, selected, daemon, tmp_path / "source-operator")
            assert source.docker.project == source_project
            assert source.request == json.loads(
                (tmp_path / "request.json").read_bytes()
            )
            assert (
                docker(
                    "run",
                    "--rm",
                    "--read-only",
                    "--network",
                    "none",
                    "--entrypoint",
                    "python",
                    "--mount",
                    "type=volume,source="
                    + provider
                    + "_bootstrap-output,target=/public,readonly",
                    RUNTIME,
                    "-S",
                    "-c",
                    "from pathlib import Path; "
                    "print(any(Path('/public').rglob('join-token')))",
                ).strip()
                == b"False"
            )
            authority(tmp_path / "https-issuer", installation)
            leaf(
                tmp_path / "https-listener",
                tmp_path / "https-issuer",
                name="server",
                uri="spiffe://test/installer",
                server_name="localhost",
            )
            exchange = Exchange(
                tmp_path / "https-exchange", installation, source.request
            )
            with Server(
                ("127.0.0.1", 0),
                exchange,
                source,
                tmp_path / "https-listener/server.crt",
                tmp_path / "https-listener/server.key",
            ) as server:
                exchange.initialize(
                    "https://localhost:" + str(server.server_port),
                    (tmp_path / "https-issuer/ca.crt").read_text(),
                )
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    invitation = exchange.invitation()
                    package = fetch(invitation, installation, source.request)
                    assert fetch(invitation, installation, source.request) == package
                finally:
                    server.shutdown()
                    thread.join(5)
        else:
            provider_task("authorize", initial=True)
            exported = json.loads(provider_task("export-bootstrap", initial=True))
            if exported.get("phase") != "EXPORTED":
                raise RuntimeError("ASC_IDENTITY_TEST_EXPORT_UNCONFIRMED")
            package = json.loads(
                docker(
                    "run",
                    "--rm",
                    "--read-only",
                    "--network",
                    "none",
                    "--memory",
                    "128m",
                    "--entrypoint",
                    "python",
                    "--mount",
                    "type=volume,source="
                    + exported["export_volume"]
                    + ",target=/export,readonly",
                    RUNTIME,
                    "-S",
                    "-c",
                    "import base64,json; from pathlib import Path; "
                    "r=Path('/export/package'); "
                    "print(json.dumps({n:base64.b64encode((r/n).read_bytes()).decode() "
                    "for n in ('plan.json','bundle.crt','join-token',"
                    "'receipt.json')}))",
                )
            )
        document = {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "role": "compute",
            "action": "import-bootstrap",
            "bootstrap": package,
        }

        def imported() -> dict[str, Any]:
            result = docker(
                "run",
                "--rm",
                "-i",
                "--name",
                prefix + "-import",
                "--label",
                "io.aelev.owner=advance-screening",
                "--label",
                "io.aelev.project=" + control,
                "--label",
                "io.aelev.installation=" + installation,
                "--label",
                "io.aelev.role=control-coordinator",
                "--user",
                "0:0",
                "--read-only",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--memory",
                "384m",
                "--pids-limit",
                "64",
                "--tmpfs",
                "/tmp:size=16m,mode=1777",
                "--env",
                "DOCKER_HOST=unix:///var/run/docker.sock",
                "--env",
                "DOCKER_CONFIG=/tmp/docker-config",
                "--mount",
                "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                "--mount",
                "type=volume,source="
                + operator_volume
                + ",target=/var/lib/aelev-installation",
                "--entrypoint",
                "python",
                INSTALLER,
                "-m",
                "advance_screening.installation_identity_operator",
                "--stdin",
                "--daemon-id",
                daemon,
                payload=json.dumps(document).encode(),
            )
            token = base64.b64decode(package["join-token"])
            if token in result or package["join-token"].encode() in result:
                raise RuntimeError("ASC_IDENTITY_TEST_SECRET_LEAK")
            return json.loads(result)

        first = imported()
        assert first["identity_ready"] and first["bootstrap_imported"]
        assert not first["runtime_switched"] and not first["queue_resumed"]
        if https_source:
            document.pop("bootstrap")
            document["action"] = "existing-agent"
        second = imported()
        assert first == second
        assert not docker(
            "volume",
            "ls",
            "-q",
            "--filter",
            "name=^" + plan.spire.project + "_installer$",
        ).strip()
        private = docker(
            "run",
            "--rm",
            "--read-only",
            "--user",
            "0:0",
            "--network",
            "none",
            "--entrypoint",
            "python",
            "--mount",
            "type=volume,source="
            + control
            + "_spire-compute-bootstrap,target=/private,readonly",
            INSTALLER,
            "-S",
            "-c",
            "import json,stat; from pathlib import Path; r=Path('/private'); "
            "print(json.dumps([(p.name,p.stat().st_uid,stat.S_IMODE(p.stat().st_mode)) "
            "for p in r.iterdir()]))",
        )
        assert all(uid == 0 and mode == 0o600 for _, uid, mode in json.loads(private))
    finally:
        # Delete only resources of these fresh exact projects; never global prune.
        for project, expected_owner in reversed(projects):
            label = (
                "io.aelev.project=" + project
                if expected_owner == "advance-screening"
                else "io.aelev.installation=" + project
            )
            for identifier in (
                docker("ps", "-aq", "--filter", "label=" + label).decode().splitlines()
            ):
                owner = (
                    docker(
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "io.aelev.owner"}}',
                        identifier,
                    )
                    .decode()
                    .strip()
                )
                if owner != expected_owner:
                    raise RuntimeError("ASC_IDENTITY_TEST_FOREIGN_CONTAINER")
                docker("rm", "--force", identifier)
            for name in (
                docker("volume", "ls", "-q", "--filter", "label=" + label)
                .decode()
                .splitlines()
            ):
                owner = (
                    docker(
                        "volume",
                        "inspect",
                        "--format",
                        '{{index .Labels "io.aelev.owner"}}',
                        name,
                    )
                    .decode()
                    .strip()
                )
                if owner != expected_owner:
                    raise RuntimeError("ASC_IDENTITY_TEST_FOREIGN_VOLUME")
                docker("volume", "rm", name)
        for name in reversed(networks):
            if name not in {provider + "-access", agent + "_default"}:
                raise RuntimeError("ASC_IDENTITY_TEST_FOREIGN_NETWORK")
            docker("network", "rm", name)
