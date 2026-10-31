"""Exercise the installed operator, real paused roles and SQL/mTLS in isolation."""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import re
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import test_spire_identity as identity_fixture
from cryptography.hazmat.primitives.asymmetric import rsa
from test_installation_identity_import import package as bootstrap_package
from test_installation_plan import public_plan

from advance_screening.events import digest, object_value
from advance_screening.installation_files import atomic
from advance_screening.installation_pki import (
    authority,
    key_bytes,
    leaf,
    request,
    sign_request,
)
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import control_descriptor, parameters
from advance_screening.json_codec import encode
from advance_screening.qwen_release import release

PG_IMAGE = (
    "postgres:17.6-bookworm@sha256:"
    "f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3"
)
SERVICE = Path(__file__).resolve().parents[1]
FIXTURE = (Path(__file__).parent / "compute_connect_fixture.py").read_text()


def prove(
    root: Path, endpoint: str, image: str, *, bootstrap: bool = False
) -> dict[str, Any]:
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
    containers: dict[str, str] = {}
    volumes: dict[str, dict[str, str]] = {}
    network: str | None = None
    daemon: str | None = None
    run = str(uuid.uuid4())
    project = "asc-connect-proof-" + run.replace("-", "")[:12]
    marker = {"io.aelev.test-run": run}

    def execute(
        *args: str, raw: bytes | None = None, timeout: int | None = 180
    ) -> bytes:
        readonly = args[:2] in {
            ("container", "inspect"),
            ("image", "inspect"),
            ("network", "inspect"),
            ("volume", "inspect"),
            ("network", "ls"),
            ("volume", "ls"),
        } or args[:1] in {("ps",), ("logs",), ("info",)}
        deadline = time.monotonic() + 20
        observed = False
        while True:
            try:
                result = subprocess.run(
                    [*base, *args],
                    input=raw,
                    capture_output=True,
                    timeout=min(timeout or 10, 10) if readonly else timeout,
                )
            except subprocess.TimeoutExpired:
                if not readonly or time.monotonic() >= deadline:
                    raise
                observed = True
                continue
            if not (
                readonly
                and result.returncode
                and b"Cannot connect to the Docker daemon" in result.stderr
                and time.monotonic() < deadline
            ):
                break
            observed = True
            time.sleep(1)  # Observe that same read; never redispatch a mutation.
        if observed and result.returncode == 0 and daemon is not None:
            actual = subprocess.run(
                [*base, "info", "--format", "{{.ID}}"], capture_output=True, timeout=10
            )
            if actual.returncode or actual.stdout.decode().strip() != daemon:
                raise ValueError("PROOF_DOCKER_DAEMON_CHANGED")
        if result.returncode:
            atomic(root / ("failure-" + uuid.uuid4().hex + ".log"), result.stderr)
            code = "PROOF_DOCKER_FAILED"
            for line in reversed(result.stderr.splitlines()):
                try:
                    value = object_value(json.loads(line))
                    if set(value) == {"code"} and re.fullmatch(
                        r"ASC_INSTALL_[A-Z0-9_]{1,96}", str(value["code"])
                    ):
                        code = value["code"]
                        break
                except ValueError:
                    pass
            raise ValueError(code)
        return result.stdout + result.stderr if args[:1] == ("logs",) else result.stdout

    def inspect(kind: str, name: str) -> dict[str, Any]:
        return json.loads(execute(kind, "inspect", name))[0]

    def options(labels: dict[str, str]) -> list[str]:
        return [
            item
            for key, value in sorted(labels.items())
            for item in ("--label", key + "=" + value)
        ]

    def volume(name: str, labels: dict[str, str], *, svid: bool = False) -> str:
        if execute("volume", "ls", "-q", "--filter", "name=^" + name + "$").strip():
            raise ValueError("PROOF_EXISTING_VOLUME_REFUSED")
        extra = (
            [
                "--opt",
                "type=tmpfs",
                "--opt",
                "device=tmpfs",
                "--opt",
                "o=size=2m,uid=10001,gid=10001,mode=0700",
            ]
            if svid
            else []
        )
        created = (
            execute(
                "volume", "create", "--driver", "local", *extra, *options(labels), name
            )
            .decode()
            .strip()
        )
        if created != name or inspect("volume", name)["Labels"] != labels:
            raise ValueError("PROOF_VOLUME_SCOPE_CHANGED")
        volumes[name] = labels
        return name

    def start(name: str, arguments: list[str], *, raw: bytes | None = None) -> str:
        if execute("ps", "-aq", "--filter", "name=^/" + name + "$").strip():
            raise ValueError("PROOF_EXISTING_CONTAINER_REFUSED")
        identifier = (
            execute("create", "--name", name, *options(marker), *arguments)
            .decode()
            .strip()
        )
        if re.fullmatch(r"[a-f0-9]{64}", identifier) is None:
            raise ValueError("PROOF_CONTAINER_SCOPE_CHANGED")
        containers[name] = identifier
        if raw is None:
            execute("start", identifier)
        else:
            # Detach stdin without interrupting the long-lived fixture process.
            execute("start", "-a", "-i", identifier, raw=raw, timeout=30)
        return identifier

    def one(
        arguments: list[str], raw: bytes | None = None, *, timeout: int | None = 180
    ) -> bytes:
        return execute(
            "run",
            "--rm",
            "-i",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            *arguments,
            raw=raw,
            timeout=timeout,
        )

    def seed(name: str, files: dict[str, tuple[bytes, int]], uid: int = 10001) -> None:
        execute(
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "CHOWN",
            "--cap-add",
            "FOWNER",
            "--user",
            "0:0",
            "--mount",
            "type=volume,source=" + name + ",target=/fixture",
            "--entrypoint",
            "python",
            image,
            "-c",
            FIXTURE,
            "seed",
            raw=encode(
                {
                    "uid": uid,
                    "files": {
                        path: {"raw": base64.b64encode(raw).decode(), "mode": mode}
                        for path, (raw, mode) in files.items()
                    },
                }
            ),
        )

    daemon = json.loads(execute("info", "--format", "{{json .}}"))["ID"]
    metadata = inspect("image", image)
    if any(
        metadata.get("Config", {}).get("Labels", {}).get(capability) != "1"
        for capability in (
            "io.aelev.asc.compute-binding",
            "io.aelev.asc.recovery-handoff",
        )
    ):
        raise ValueError("PROOF_IMAGE_INCOMPATIBLE")
    inspect("image", PG_IMAGE)
    raw_plan = public_plan()
    raw_plan["installation_id"] = str(uuid.uuid4())
    raw_plan["environment"] = "test"
    raw_plan["kafka"]["protocol"] = "SSL"
    raw_plan["control"]["project"] = project
    raw_plan["compute"].update(
        project=project + "-compute", url="https://compute.asc.test:18190"
    )
    if bootstrap:
        raw_plan["compute"]["node_id"] = str(uuid.uuid4())
    raw_plan["spire"].update(
        project=project + "-issuer",
        trust_domain=identity_fixture.TRUST,
        ttl_seconds=1800,
    )
    raw_plan["images"]["installer"] = image
    for kind, port in (("addresses", 5432), ("management_addresses", 8008)):
        raw_plan["postgresql"][kind] = [
            {"host": f"postgres-{number}.asc.test", "port": port}
            for number in (1, 2, 3)
        ]
    plan = Plan.model_validate(raw_plan)
    identity_fixture.INSTALLATION = plan.installation_id
    owner = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": plan.installation_id,
        "io.aelev.project": project,
    }

    def owned(role: str) -> dict[str, str]:
        return {**owner, "io.aelev.role": role}

    try:
        network_name = project + "_access"
        identifiers = execute("network", "ls", "-q").decode().splitlines()
        records: list[dict[str, Any]] = json.loads(
            execute("network", "inspect", *identifiers)
        )
        used: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for row in records:
            ipam: dict[str, Any] = row.get("IPAM") or {}
            configurations: list[dict[str, Any]] = ipam.get("Config") or []
            for configuration in configurations:
                if configuration.get("Subnet"):
                    used.append(
                        ipaddress.ip_network(configuration["Subnet"], strict=False)
                    )
        subnet = next(
            candidate
            for candidate in ipaddress.ip_network("10.254.0.0/16").subnets(
                new_prefix=24
            )
            if not any(candidate.overlaps(other) for other in used)
        )
        network = (
            execute(
                "network",
                "create",
                "--internal",
                "--subnet",
                str(subnet),
                *options(owned("access")),
                network_name,
            )
            .decode()
            .strip()
        )
        for role in ("operator", "database", "model-release", "qwen-client"):
            volume(project + "_" + role, owned(role))
        svid = volume(
            plan.agent_project("control") + "_svid",
            {
                "io.aelev.owner": "infrastructure-spire",
                "io.aelev.installation": plan.agent_project("control"),
                "io.aelev.role": "svid",
            },
            svid=True,
        )
        # tmpfs belongs to a live mount, just like the real SVID producer.
        start(
            project + "-svid-holder",
            [
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--memory",
                "32m",
                "--mount",
                "type=volume,source=" + svid + ",target=/svid",
                "--entrypoint",
                "python",
                image,
                "-S",
                "-c",
                "import time; time.sleep(1200)",
            ],
        )
        pg_tls = volume(
            project + "_fixture-pg-tls", {**marker, "io.aelev.role": "fixture-pg-tls"}
        )
        facade_volume = volume(
            project + "_fixture-facade", {**marker, "io.aelev.role": "fixture-facade"}
        )
        ca = root / "sql-ca"
        authority(ca, plan.installation_id)
        leaf(
            root / "sql-server",
            ca,
            name="server",
            uri="spiffe://test/sql/server",
            server_name="postgres-1.asc.test",
        )
        client_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        client_cert = sign_request(
            request(client_key, "advance_screening"),
            ca,
            common_name="advance_screening",
            uri="spiffe://test/sql/client",
        )
        hba = (
            b"local all all trust\n"
            b"hostssl advance_screening advance_screening all cert\n"
            b"host all all all reject\n"
        )
        seed(
            pg_tls,
            {
                "server.crt": ((root / "sql-server/server.crt").read_bytes(), 0o644),
                "server.key": ((root / "sql-server/server.key").read_bytes(), 0o600),
                "ca.crt": ((ca / "ca.crt").read_bytes(), 0o644),
                "pg_hba.conf": (hba, 0o644),
                "init-password": (secrets.token_urlsafe(32).encode(), 0o600),
            },
            999,
        )
        pg = start(
            project + "-postgres",
            [
                "--network",
                network_name,
                "--network-alias",
                "postgres-1.asc.test",
                "--network-alias",
                "postgres-2.asc.test",
                "--network-alias",
                "postgres-3.asc.test",
                "--read-only",
                "--memory",
                "256m",
                "--cpus",
                "0.5",
                "--tmpfs",
                "/var/lib/postgresql/data:size=192m,mode=700",
                "--tmpfs",
                "/var/run/postgresql:size=8m,mode=1777",
                "--tmpfs",
                "/tmp:size=8m,mode=1777",
                "--mount",
                "type=volume,source=" + pg_tls + ",target=/fixture,readonly",
                "--env",
                "POSTGRES_HOST_AUTH_METHOD=reject",
                "--env",
                "POSTGRES_PASSWORD_FILE=/fixture/init-password",
                PG_IMAGE,
                "-c",
                "ssl=on",
                "-c",
                "ssl_cert_file=/fixture/server.crt",
                "-c",
                "ssl_key_file=/fixture/server.key",
                "-c",
                "ssl_ca_file=/fixture/ca.crt",
                "-c",
                "hba_file=/fixture/pg_hba.conf",
                "-c",
                "shared_buffers=16MB",
            ],
        )
        deadline = time.monotonic() + 120
        while True:
            if inspect("container", pg)["State"].get("Running") is not True:
                atomic(root / "postgres.log", execute("logs", pg))
                raise ValueError("PROOF_POSTGRES_EXITED")
            try:
                execute("exec", pg, "pg_isready", "-U", "postgres", timeout=10)
                break
            except (ValueError, subprocess.TimeoutExpired):
                if time.monotonic() >= deadline:
                    raise ValueError("PROOF_POSTGRES_NOT_READY") from None
                time.sleep(1)
        execute(
            "exec",
            "-i",
            pg,
            "psql",
            "-U",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            raw=(
                b"CREATE ROLE advance_screening LOGIN;\n"
                b"CREATE DATABASE advance_screening OWNER advance_screening;\n"
            ),
        )
        query = urlencode(
            {
                "sslmode": "verify-full",
                "target_session_attrs": "read-write",
                "connect_timeout": "3",
                "sslcert": "/run/secrets/database/client.crt",
                "sslkey": "/run/secrets/database/client.key",
                "sslrootcert": "/run/secrets/database/ca.crt",
            }
        )
        url = (
            "postgresql+psycopg://advance_screening@postgres-1.asc.test/advance_screening?"
            + query
        ).encode()
        credentials = {
            "url": url,
            "password": uuid.uuid4().hex.encode(),
            "ca.crt": (ca / "ca.crt").read_bytes(),
            "client.crt": client_cert,
            "client.key": key_bytes(client_key),
        }
        for role, files in (("database", credentials),):
            one(
                [
                    "--network",
                    "none",
                    "--user",
                    "0:0",
                    "--cap-add",
                    "CHOWN",
                    "--cap-add",
                    "FOWNER",
                    "--mount",
                    "type=volume,source="
                    + project
                    + "_"
                    + role
                    + ",target=/var/lib/aelev-material",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "advance_screening.installation_material",
                    "initialize",
                    "--root",
                    "/var/lib/aelev-material",
                    "--role",
                    role,
                ]
            )
            one(
                [
                    "--network",
                    "none",
                    "--user",
                    "10001:10001",
                    "--mount",
                    "type=volume,source="
                    + project
                    + "_"
                    + role
                    + ",target=/var/lib/aelev-material",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "advance_screening.installation_material",
                    "seed",
                    "--root",
                    "/var/lib/aelev-material",
                ],
                encode(
                    {
                        "owner": "advance-screening",
                        "schema_version": 1,
                        "installation_id": plan.installation_id,
                        "role": role,
                        "files": {
                            name: base64.b64encode(raw).decode()
                            for name, raw in files.items()
                        },
                    }
                ),
            )
        mounts = [
            "--mount",
            "type=volume,source="
            + project
            + "_database,target=/run/secrets/database,readonly",
        ]
        environment = [
            "--env",
            "AELEV_ASC_MODE=SERVICE",
            "--env",
            "AELEV_ASC_ENVIRONMENT=test",
            "--env",
            "AELEV_ASC_DATABASE_URL_FILE=/run/secrets/database/url",
        ]
        one(
            [
                "--network",
                network_name,
                "--user",
                "10001:10001",
                *mounts,
                *environment,
                "--entrypoint",
                "python",
                image,
                "-m",
                "advance_screening.runtime",
                "migrate",
            ]
        )
        sys.stdout.write(
            encode({"phase": "fixture_sql_mtls_migrated", "project": project}).decode()
            + "\n"
        )
        sys.stdout.flush()
        lock = json.loads((SERVICE / "model-lock.json").read_bytes())
        release_raw = encode(
            release(
                lock,
                {
                    "owner": "advance-screening",
                    "model_digest": lock["models"][0]["sha256"],
                    "binary_digest": "fixture-engine",
                },
            )
        )
        for role, files in (("model-release", {"qwen-review.json": release_raw}),):
            one(
                [
                    "--network",
                    "none",
                    "--user",
                    "0:0",
                    "--cap-add",
                    "CHOWN",
                    "--cap-add",
                    "FOWNER",
                    "--mount",
                    "type=volume,source="
                    + project
                    + "_"
                    + role
                    + ",target=/var/lib/aelev-material",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "advance_screening.installation_material",
                    "initialize",
                    "--root",
                    "/var/lib/aelev-material",
                    "--role",
                    role,
                ]
            )
            one(
                [
                    "--network",
                    "none",
                    "--user",
                    "10001:10001",
                    "--mount",
                    "type=volume,source="
                    + project
                    + "_"
                    + role
                    + ",target=/var/lib/aelev-material",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "advance_screening.installation_material",
                    "seed",
                    "--root",
                    "/var/lib/aelev-material",
                ],
                encode(
                    {
                        "owner": "advance-screening",
                        "schema_version": 1,
                        "installation_id": plan.installation_id,
                        "role": role,
                        "files": {
                            name: base64.b64encode(raw).decode()
                            for name, raw in files.items()
                        },
                    }
                ),
            )
        # Client initialization uses its production producer, not handwritten markers.
        descriptor = control_descriptor(parameters(plan))
        old = {**descriptor, "url": "https://previous.asc.test:18190"}
        one(
            [
                "--network",
                "none",
                "--user",
                "0:0",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "FOWNER",
                "--mount",
                "type=volume,source="
                + project
                + "_qwen-client,target=/var/lib/aelev-material",
                "--entrypoint",
                "python",
                image,
                "-m",
                "advance_screening.installation_material",
                "initialize",
                "--root",
                "/var/lib/aelev-material",
                "--role",
                "qwen-client",
            ]
        )
        one(
            [
                "--network",
                "none",
                "--user",
                "10001:10001",
                "--mount",
                "type=volume,source=" + project + "_qwen-client,target=/fixture",
                "--entrypoint",
                "python",
                image,
                "-c",
                "import json,sys; from pathlib import Path; "
                "from advance_screening.installation_spire import configure; "
                "configure(json.load(sys.stdin),Path('/fixture'),'control')",
            ],
            encode({**parameters(plan), "compute_url": old["url"]}),
        )
        tls_authority = cast(Any, identity_fixture.authority).__wrapped__()
        for target, role in (
            (root / "client-svid", "control"),
            (root / "facade/server-svid", "compute"),
        ):
            identity_fixture.material(
                target,
                role,
                tls_authority,
                dns_name="compute.asc.test" if role == "compute" else "localhost",
                ttl_seconds=plan.spire.ttl_seconds,
            )

        def tree(path: Path) -> dict[str, tuple[bytes, int]]:
            return {
                str(item.relative_to(path)): (item.read_bytes(), 0o600)
                for item in path.rglob("*")
                if item.is_file()
            }

        seed(svid, tree(root / "client-svid"))
        facade_files = tree(root / "facade")
        facade_files["configuration.json"] = (
            encode(
                {
                    "installation_id": plan.installation_id,
                    "trust_domain": plan.spire.trust_domain,
                    "model_digest": lock["models"][0]["sha256"],
                }
            ),
            0o600,
        )
        seed(facade_volume, facade_files)
        # A synthetic fixture produces SVIDs; no SPIRE server is started.
        start(
            project + "-facade",
            [
                "--network",
                network_name,
                "--network-alias",
                "compute.asc.test",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--user",
                "10001:10001",
                "--memory",
                "192m",
                "--mount",
                "type=volume,source=" + facade_volume + ",target=/fixture",
                "--mount",
                "type=volume,source=" + svid + ",target=/client-svid",
                "--entrypoint",
                "python",
                image,
                "-c",
                FIXTURE,
                "serve",
            ],
        )
        role_mounts = [
            *mounts,
            "--mount",
            "type=volume,source="
            + project
            + "_model-release,target=/run/model,readonly",
            "--mount",
            "type=volume,source="
            + project
            + "_qwen-client,target=/run/qwen,readonly,volume-subpath=qwen",
            "--mount",
            "type=volume,source=" + svid + ",target=/run/qwen/svid,readonly",
        ]
        for role in ("worker", "trainer"):
            labels = {
                **owned(role),
                "com.docker.compose.project": project,
                "com.docker.compose.service": "advance-screening-" + role,
            }
            start(
                project + "-advance-screening-" + role + "-1",
                [
                    *options(labels),
                    "--network",
                    network_name,
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--user",
                    "10001:10001",
                    "--memory",
                    "384m",
                    "--cpus",
                    "0.5",
                    "--tmpfs",
                    "/tmp:size=16m,mode=1777",
                    *role_mounts,
                    *environment,
                    "--env",
                    "AELEV_ASC_HEALTH_ROLE=" + role,
                    "--env",
                    "AELEV_ASC_QWEN_ROOT=/run/qwen",
                    "--env",
                    "AELEV_ASC_MODEL_FILE=/run/model/qwen-review.json",
                    "--env",
                    "AELEV_ASC_MODEL_DIGEST=" + digest(release_raw),
                    "--health-cmd",
                    "python -S -m advance_screening.health_signal",
                    "--health-interval",
                    "3s",
                    "--health-timeout",
                    "5s",
                    "--health-retries",
                    "20",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "advance_screening.runtime",
                    role,
                ],
            )
        deadline = time.monotonic() + 180
        while True:
            rows = [
                inspect(
                    "container",
                    containers[project + "-advance-screening-" + role + "-1"],
                )
                for role in ("worker", "trainer")
            ]
            if all(
                row["State"].get("Health", {}).get("Status") == "healthy"
                for row in rows
            ):
                break
            if (
                any(row["State"].get("Running") is not True for row in rows)
                or time.monotonic() >= deadline
            ):
                for row in rows:
                    atomic(root / (row["Id"] + ".log"), execute("logs", row["Id"]))
                raise ValueError("PROOF_ROLES_NOT_HEALTHY")
            time.sleep(2)
        before_roles = {
            row["Id"]: (row["State"]["StartedAt"], row["RestartCount"]) for row in rows
        }
        sys.stdout.write(
            encode(
                {"phase": "actual_paused_roles_healthy", "project": project}
            ).decode()
            + "\n"
        )
        sys.stdout.flush()

        def database_state() -> bytes:
            return execute(
                "exec",
                pg,
                "psql",
                "-U",
                "postgres",
                "-d",
                "advance_screening",
                "-A",
                "-t",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "SELECT json_build_object('commands',"
                "(SELECT json_agg(p ORDER BY role) FROM "
                "(SELECT role,desired_state,revision FROM process_control) p),"
                "'selection',(SELECT count(*) FROM stage_model_selection),"
                "'jobs',(SELECT count(*) FROM stage_job),"
                "'training_jobs',(SELECT count(*) FROM stage_training_job),"
                "'training_cycles',(SELECT count(*) FROM stage_training_cycle))::text",
            )

        before_database = database_state()

        def connect(
            document: dict[str, Any], *, initial: bool = False
        ) -> dict[str, Any]:
            assert daemon is not None
            payload = document
            entry = [
                "-m",
                "advance_screening.installation_recovery_handoff",
                "--project",
                project,
                "--installation-id",
                plan.installation_id,
                "--daemon-id",
                daemon,
            ]
            if initial and bootstrap:
                boot = root / "bootstrap-issuer"
                authority(boot, plan.installation_id)
                leaf(
                    root / "bootstrap-server",
                    boot,
                    name="server",
                    uri="spiffe://test/installer",
                    server_name="localhost",
                )
                package, request = bootstrap_package(
                    plan, root / "bootstrap-registration"
                )
                payload = {
                    "document": document,
                    "daemon_id": daemon,
                    "request": request,
                    "package": package,
                    "tls": {
                        name: base64.b64encode(path.read_bytes()).decode()
                        for name, path in {
                            "ca.crt": boot / "ca.crt",
                            "server.crt": root / "bootstrap-server/server.crt",
                            "server.key": root / "bootstrap-server/server.key",
                        }.items()
                    },
                }
                entry = ["-c", FIXTURE, "bootstrap-connect"]
            raw = one(
                [
                    "--network",
                    "none",
                    "--user",
                    "0:0",
                    "--memory",
                    "384m",
                    "--tmpfs",
                    "/tmp:size=32m,mode=1777",
                    *options({**owned("control-coordinator"), **marker}),
                    "--env",
                    "DOCKER_HOST=unix:///var/run/docker.sock",
                    "--env",
                    "DOCKER_CONFIG=/tmp/docker-config",
                    "--mount",
                    "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                    "--mount",
                    "type=volume,source="
                    + project
                    + "_operator,target=/var/lib/aelev-installation",
                    "--entrypoint",
                    "python",
                    image,
                    *entry,
                ],
                encode(payload),
                timeout=None,
            )
            return json.loads(raw)

        document = {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "compute-connect",
            "plan": plan.public(),
        }
        first = connect(document, initial=True)
        if bootstrap:
            document["operation_id"] = first["operation_id"]
        if (
            first.get("binding_applied") is not True
            or first.get("release_digest") != digest(release_raw)
            or any(
                first.get(key) is not False
                for key in ("model_ready", "inference_requested", "queue_resumed")
            )
        ):
            raise ValueError("PROOF_RESULT_INVALID")

        def client_state() -> dict[str, Any]:
            return json.loads(
                one(
                    [
                        "--network",
                        "none",
                        "--user",
                        "10001:10001",
                        "--mount",
                        "type=volume,source="
                        + project
                        + "_qwen-client,target=/fixture,readonly",
                        "--entrypoint",
                        "python",
                        image,
                        "-c",
                        "import hashlib,json; from pathlib import Path; "
                        "root=Path('/fixture/qwen'); "
                        "hashes={str(p.relative_to(root)):"
                        "hashlib.sha256(p.read_bytes()).hexdigest() "
                        "for p in root.rglob('*') if p.is_file()}; "
                        "print(json.dumps(hashes,sort_keys=True))",
                    ]
                )
            )

        first_client = client_state()
        snapshots = [
            member
            for name, member in first_client.items()
            if name.endswith("/source-connection.json")
        ]
        if first_client.get("connection.json") != digest(
            encode(descriptor)
        ).removeprefix("sha256:") or snapshots != [
            digest(encode(old)).removeprefix("sha256:")
        ]:
            raise ValueError("PROOF_CONNECTION_FILE_MISMATCH")
        if connect(document) != first:
            raise ValueError("PROOF_REPEAT_CHANGED_RESULT")
        if client_state() != first_client:
            raise ValueError("PROOF_REPEAT_CHANGED_CLIENT_JOURNAL")
        deadline = time.monotonic() + 45
        while True:
            observed = execute(
                "exec",
                pg,
                "psql",
                "-U",
                "postgres",
                "-d",
                "advance_screening",
                "-A",
                "-t",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "SELECT count(*) FROM stage_runtime_status WHERE role='worker' "
                "AND blocker='ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE' "
                "AND heartbeat_at>now()-interval '30 seconds'",
            ).strip()
            if observed == b"1":
                break
            if time.monotonic() >= deadline:
                raise ValueError("PROOF_WORKER_DID_NOT_OBSERVE_NEW_CONNECTION")
            time.sleep(1)
        after_roles = {
            row["Id"]: (row["State"]["StartedAt"], row["RestartCount"])
            for row in (inspect("container", identifier) for identifier in before_roles)
        }
        if after_roles != before_roles or database_state() != before_database:
            raise ValueError("PROOF_PRESERVATION_FAILED")
        result = {
            "owner": "advance-screening-test",
            "code": "ASC_COMPUTE_CONNECT_OPERATOR_PROOF_PASSED",
            "project": project,
            "daemon_id": daemon,
            "image": image,
            "actual_paused_roles": 2,
            "bootstrap_https_automatic_connection": bootstrap,
            "sql_mtls": True,
            "mounted_svid_mtls": True,
            "repeat_preserved": True,
            "processes_restarted": False,
            "model_started": False,
            "queue_commands_and_selection_preserved": True,
            "connection_and_journal_verified": True,
            "worker_observed_blocked_model_without_restart": True,
            "database_snapshot_sha256": digest(before_database),
            "client_tree_sha256": digest(encode(first_client)),
            "release_digest": digest(release_raw),
            "cleanup_complete": False,
            "working_state_accessed": False,
        }
        atomic(root / "result.json", encode(result))
        return result
    finally:
        for name, identifier in reversed(list(containers.items())):
            row = inspect("container", identifier)
            if (
                row["Id"] != identifier
                or row["Name"] != "/" + name
                or any(
                    row.get("Config", {}).get("Labels", {}).get(k) != v
                    for k, v in marker.items()
                )
            ):
                raise ValueError("PROOF_CLEANUP_SCOPE_CHANGED")
            execute("rm", "--force", identifier)
        for name, labels in reversed(list(volumes.items())):
            if inspect("volume", name).get("Labels") != labels:
                raise ValueError("PROOF_CLEANUP_SCOPE_CHANGED")
            execute("volume", "rm", name)
        if network is not None:
            row = inspect("network", network)
            if row["Id"] != network or row.get("Labels") != owned("access"):
                raise ValueError("PROOF_CLEANUP_SCOPE_CHANGED")
            execute("network", "rm", network)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--bootstrap", action="store_true")
    args = parser.parse_args()
    result = prove(args.root, args.endpoint, args.image, bootstrap=args.bootstrap)
    result["cleanup_complete"] = True
    atomic(args.root / "result.json", encode(result))
    sys.stdout.write(encode(result).decode() + "\n")


if __name__ == "__main__":
    main()
