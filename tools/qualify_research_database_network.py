#!/usr/bin/env python3
"""Qualify owner SQL clients against a bounded test-only TLS server fixture.

Run in a Linux controller whose absolute source/evidence paths are visible to
that Engine. This is bounded SQL transport proof, not platform admission/E2E.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any


def run(
    *args: str, check: bool = True, timeout: int = 90
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {args[0]}\n{result.stderr[-2000:]}"
        )
    return result


def docker(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return run("docker", *args, **kwargs)


def inventory() -> dict[str, list[str]]:
    return {
        kind: sorted(set(docker(*command).stdout.split()))
        for kind, command in {
            "containers": ("ps", "-aq", "--no-trunc"),
            "volumes": ("volume", "ls", "-q"),
            "networks": ("network", "ls", "-q", "--no-trunc"),
        }.items()
    }


def write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    path.chmod(0o600)


def certificate(
    directory: Path, name: str, cn: str, ca: str, *, server: bool = False
) -> None:
    run(
        "openssl",
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(directory / f"{name}.key"),
        "-out",
        str(directory / f"{name}.csr"),
        "-subj",
        "/CN=" + cn,
    )
    extension = directory / f"{name}.ext"
    write(
        extension,
        "extendedKeyUsage="
        + ("serverAuth" if server else "clientAuth")
        + ("\nsubjectAltName=DNS:" + cn if server else "")
        + "\n",
    )
    run(
        "openssl",
        "x509",
        "-req",
        "-in",
        str(directory / f"{name}.csr"),
        "-CA",
        str(directory / f"{ca}.crt"),
        "-CAkey",
        str(directory / f"{ca}.key"),
        "-CAcreateserial",
        "-days",
        "2",
        "-out",
        str(directory / f"{name}.crt"),
        "-extfile",
        str(extension),
    )
    (directory / f"{name}.key").chmod(0o600)


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    engine = docker("info", "--format", "{{.ID}}").stdout.strip()
    if engine != args.expected_engine_id:
        raise ValueError("QUALIFICATION_ENGINE_ID_MISMATCH")
    before = inventory()
    if before["containers"] or before["volumes"]:
        raise ValueError("QUALIFICATION_REQUIRES_EMPTY_DISPOSABLE_ENGINE")
    prefix = "drp-sql-tls-" + secrets.token_hex(5)
    client_images = json.loads(args.client_images.read_text())
    sources = {}
    for owner in ("policy-management", "discovery-scope"):
        directory = args.root / "services/research-management" / owner
        for relative in (
            "compose.yml",
            ".env.example",
            "deployment/compose.database-network.yml",
            "test/compose.database-tls.yml",
            "test/database-network/pg_hba.conf",
            "test/database-network/prepare-server-identity.sh",
            "deployment/prepare_database_client_identity.py",
            "poetry.lock",
            "src/"
            + owner.replace("-", "_")
            + "/"
            + ("environment.py" if owner == "policy-management" else "storage.py"),
        ):
            path = directory / relative
            sources[path.relative_to(args.root).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    report: dict[str, Any] = {
        "engine_id": engine,
        "scope": prefix,
        "before": before,
        "owners": [],
        "platform_admission": False,
        "sources": sources,
        "qualifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "status": "FAIL",
    }
    client_network = prefix + "-client"
    projects: list[list[str]] = []
    baseline_images = set(docker("image", "ls", "-aq", "--no-trunc").stdout.split())
    try:
        docker(
            "network",
            "create",
            "--label",
            "io.aelev.qualification=" + prefix,
            client_network,
        )
        gateway = json.loads(docker("network", "inspect", client_network).stdout)[0][
            "IPAM"
        ]["Config"][0]["Gateway"]
        # The client resolves a declared server hostname to a node address. It
        # never shares the server's bridge, alias or container address.
        for index, (owner, env_prefix, user, port) in enumerate(
            (
                ("policy-management", "AELEV_PMS_", "policy_management", 25433),
                ("discovery-scope", "AELEV_DSC_", "discovery_scope", 25432),
            )
        ):
            source = args.root / "services/research-management" / owner
            case = args.evidence / owner
            pki = case / "pki"
            pki.mkdir(parents=True)
            for ca in ("ca", "foreign-ca"):
                run(
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-keyout",
                    str(pki / f"{ca}.key"),
                    "-out",
                    str(pki / f"{ca}.crt"),
                    "-subj",
                    "/CN=" + prefix + "-" + ca,
                    "-days",
                    "2",
                )
                (pki / f"{ca}.key").chmod(0o600)
            hostname = owner + ".database.test"
            certificate(pki, "server", hostname, "ca", server=True)
            certificate(pki, "client", user, "ca")
            certificate(pki, "wrong-cn", "foreign_role", "ca")
            certificate(pki, "foreign-client", user, "foreign-ca")
            identity = case / "server-input"
            identity.mkdir()
            for name in ("ca.crt", "server.crt", "server.key"):
                write(identity / name, (pki / name).read_text())
            client = case / "client"
            client.mkdir()
            password = secrets.token_hex(24)
            write(case / "password", password + "\n")
            write(case / "native-psql.env", "PGPASSWORD=" + password + "\n")
            client_input = case / "client-input"
            client_input.mkdir()
            directory = (
                "/run/secrets/database-client"
                if index == 0
                else "/run/secrets/database"
            )
            write(
                client_input / "url",
                (
                    f"postgresql+psycopg://{user}:{password}@/{user}"
                    f"?host={hostname},{hostname},{hostname}&port=1,2,{port}"
                    "&sslmode=verify-full&target_session_attrs=read-write"
                    f"&sslrootcert={directory}/ca.crt&sslcert={directory}/client.crt"
                    f"&sslkey={directory}/client.key\n"
                ),
            )
            for name in ("ca.crt", "client.crt", "client.key"):
                write(client_input / name, (pki / name).read_text())
            write(client / "password", f"*:*:{user}:{user}:{password}\n")
            write(client / "wrong-password", f"*:*:{user}:{user}:wrong\n")
            for name in (
                "ca.crt",
                "client.crt",
                "client.key",
                "foreign-ca.crt",
                "foreign-client.crt",
                "foreign-client.key",
                "wrong-cn.crt",
                "wrong-cn.key",
            ):
                write(client / name, (pki / name).read_text())
            values = dict(
                line.split("=", 1)
                for line in (source / ".env.example").read_text().splitlines()
                if line and not line.startswith("#") and "=" in line
            )
            updates = {
                "COMPOSE_PROJECT": prefix + "-" + str(index),
                "DATABASE_BIND_ADDRESS": gateway,
                "DATABASE_PUBLIC_PORT": str(port),
                "DATABASE_HOST": hostname,
                "DATABASE_PORT": str(port),
                "DATABASE_NETWORK_SUBNET": f"10.207.{index}.0/24",
                "DATABASE_SERVER_SECRET_ROOT": str(identity),
                "DATABASE_CLIENT_SECRET_ROOT": str(client_input),
                "DATABASE_SECRET_ROOT": str(client_input),
                "DATABASE_SERVER_PASSWORD_SOURCE": str(case / "password"),
                "DATABASE_PASSWORD_SOURCE": str(case / "password"),
            }
            values.update({env_prefix + key: value for key, value in updates.items()})
            values[env_prefix + "IMAGE"] = client_images[owner]
            if index == 0:
                values[env_prefix + "DATABASE_IMAGE"] = args.pms_image
            env = case / "owner.env"
            write(env, "".join(f"{key}={value}\n" for key, value in values.items()))
            command = [
                "compose",
                "--project-directory",
                str(source),
                "--env-file",
                str(env),
                "-p",
                prefix + "-" + str(index),
                "-f",
                str(source / "compose.yml"),
                "-f",
                str(source / "deployment/compose.database-network.yml"),
                "-f",
                str(source / "test/compose.database-tls.yml"),
                "--profile",
                "*",
            ]
            model = json.loads(docker(*command, "config", "--format", "json").stdout)
            write(case / "rendered.json", json.dumps(model, indent=2) + "\n")
            role = owner + "-database"
            server = model["services"][role]
            image = server["image"]
            if "@sha256:" not in image and not image.startswith("sha256:"):
                raise ValueError("QUALIFICATION_REQUIRES_EXACT_DATABASE_IMAGE")
            if docker("image", "inspect", image, check=False).returncode:
                docker("pull", image, timeout=300)
            image_metadata = json.loads(docker("image", "inspect", image).stdout)[0]
            if image_metadata["Architecture"] != (
                "arm64" if os.uname().machine == "aarch64" else "amd64"
            ):
                raise ValueError("QUALIFICATION_REQUIRES_NATIVE_IMAGE")
            assert set(server["networks"]) == {owner + "-database-network"}
            assert all(
                mount.get("target") != "/run/secrets/database"
                for mount in server["volumes"]
            )
            assert all(
                "client" not in entry["source"] for entry in server.get("secrets", [])
            )
            for name, definition in model["services"].items():
                if name in (owner + "-migrator", owner + "-api", owner + "-outbox") or (
                    index == 0 and name.endswith(("-consumer", "-retry"))
                ):
                    assert (
                        definition["environment"][env_prefix + "DATABASE_SSLMODE"]
                        == "verify-full"
                    )
                    assert (
                        definition["environment"][env_prefix + "DATABASE_URL_FILE"]
                        == directory + "/url"
                    )
                    assert owner + "-database-network" in definition["networks"]
            projects.append(command)
            docker(
                *command,
                "run",
                "--rm",
                "--no-deps",
                owner + "-database-client-identity-preparer",
            )
            docker(
                *command,
                "run",
                "--rm",
                "--no-deps",
                owner + "-database-identity-preparer",
            )
            docker(*command, "up", "-d", "--no-deps", role)
            container = docker(*command, "ps", "-q", role).stdout.strip()
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                state = json.loads(docker("inspect", container).stdout)[0]
                if state["State"].get("Health", {}).get("Status") == "healthy":
                    break
                if not state["State"]["Running"]:
                    raise RuntimeError("QUALIFICATION_DATABASE_EXITED")
                time.sleep(1)
            else:
                raise RuntimeError("QUALIFICATION_DATABASE_NOT_HEALTHY")
            assert client_network not in state["NetworkSettings"]["Networks"]
            key = docker(
                "exec",
                container,
                "sh",
                "-c",
                "id -u postgres\n"
                'stat -c "%u %a" /run/secrets/database-server/server.key',
            ).stdout.split()
            assert key == [key[0], key[0], "600"]

            def sql(
                query: str,
                configuration: tuple[str, int, str, Path, str] = (
                    hostname,
                    port,
                    user,
                    client,
                    image,
                ),
                native_identity: bool = False,
                native_volume: str = model["volumes"][
                    owner + "-database-client-identity"
                ]["name"],
                native_environment: Path = case / "native-psql.env",
                changes: dict[str, str] | None = None,
            ) -> subprocess.CompletedProcess[str]:
                hostname, port, user, client, image = configuration
                environment = {
                    "PGHOST": hostname,
                    "PGPORT": str(port),
                    "PGUSER": user,
                    "PGDATABASE": user,
                    "PGSSLMODE": "verify-full",
                    "PGTARGETSESSIONATTRS": "read-write",
                    "PGSSLROOTCERT": "/identity/ca.crt",
                    "PGSSLCERT": "/identity/client.crt",
                    "PGSSLKEY": "/identity/client.key",
                    "PGPASSFILE": "/identity/password",
                    "PGCONNECT_TIMEOUT": "5",
                }
                environment.update(changes or {})
                mount = f"type=bind,source={client},target=/identity,readonly"
                uid = f"{os.getuid()}:{os.getgid()}"
                if native_identity:
                    mount = (
                        f"type=volume,source={native_volume},target=/identity,readonly"
                    )
                    uid = "10001:10001"
                call = [
                    "run",
                    "--rm",
                    "--network",
                    client_network,
                    "--user",
                    uid,
                    "--add-host",
                    hostname + ":" + gateway,
                    "--add-host",
                    "wrong.database.test:" + gateway,
                    "--mount",
                    mount,
                ]
                for name, value in environment.items():
                    call += ["-e", name + "=" + value]
                if native_identity:
                    call += ["--env-file", str(native_environment)]
                    environment_command = (
                        "test -r /identity/url\n"
                        "unset PGPASSFILE\n"
                        'exec psql -XAt -v ON_ERROR_STOP=1 -c "$1"'
                    )
                    return docker(
                        *call,
                        "--entrypoint",
                        "sh",
                        image,
                        "-ec",
                        environment_command,
                        "psql",
                        query,
                        check=False,
                    )
                return docker(
                    *call,
                    "--entrypoint",
                    "psql",
                    image,
                    "-XAt",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    query,
                    check=False,
                )

            positive = sql(
                "SELECT ssl,version,client_dn FROM pg_stat_ssl "
                "WHERE pid=pg_backend_pid()"
            )
            assert positive.returncode == 0, positive.stderr
            assert positive.stdout.strip().startswith("t|TLSv1.")
            assert "CN=" + user in positive.stdout
            checks = [
                {
                    "case": "published_port_cross_bridge_sql",
                    "status": "PASS",
                    "sql": positive.stdout.strip(),
                }
            ]
            report["owners"].append(
                {
                    "owner": owner,
                    "image": image,
                    "image_id": image_metadata["Id"],
                    "architecture": image_metadata["Architecture"],
                    "checks": checks,
                    "server_key_uid": key[0],
                    "client_network": client_network,
                    "server_networks": list(state["NetworkSettings"]["Networks"]),
                }
            )
            native = sql("SELECT 1", native_identity=True)
            assert native.returncode == 0 and native.stdout.strip() == "1", (
                native.stderr
            )
            checks.append(
                {"case": "runtime_uid_10001_native_credentials", "status": "PASS"}
            )
            client_image = client_images[owner]
            client_metadata = json.loads(
                docker("image", "inspect", client_image).stdout
            )[0]
            assert client_metadata["Architecture"] == image_metadata["Architecture"]
            assert client_metadata["Config"]["User"] == "10001:10001"
            credential_volume = model["volumes"][owner + "-database-client-identity"][
                "name"
            ]
            run(
                "openssl",
                "req",
                "-new",
                "-key",
                str(pki / "client.key"),
                "-subj",
                "/CN=" + user,
                "-out",
                str(pki / "renewed.csr"),
            )
            run(
                "openssl",
                "x509",
                "-req",
                "-in",
                str(pki / "renewed.csr"),
                "-CA",
                str(pki / "ca.crt"),
                "-CAkey",
                str(pki / "ca.key"),
                "-CAcreateserial",
                "-days",
                "2",
                "-extfile",
                str(pki / "client.ext"),
                "-out",
                str(pki / "renewed.crt"),
            )
            expected_leaf = hashlib.sha256(
                (pki / "renewed.crt").read_bytes()
            ).hexdigest()
            delivery = (
                "from pathlib import Path; import os; "
                "path=Path('/identity/client.crt'); "
                "path.write_bytes(Path('/renewed.crt').read_bytes()); "
                "path.chmod(0o600); os.chown(path,10001,10001)"
            )
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "0:0",
                "--mount",
                f"type=volume,source={credential_volume},target=/identity",
                "--mount",
                f"type=bind,source={pki / 'renewed.crt'},target=/renewed.crt,readonly",
                "--entrypoint",
                "python",
                client_image,
                "-c",
                delivery,
            )
            repeated = docker(
                *command,
                "run",
                "--rm",
                "--no-deps",
                owner + "-database-client-identity-preparer",
            )
            assert json.loads(repeated.stdout)["state"] == "PRESERVED"
            observed_leaf = docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "10001:10001",
                "--mount",
                f"type=volume,source={credential_volume},target=/identity,readonly",
                "--entrypoint",
                "python",
                client_image,
                "-c",
                "from pathlib import Path; import hashlib; "
                "print(hashlib.sha256(Path('/identity/client.crt').read_bytes()).hexdigest())",
            ).stdout.strip()
            assert observed_leaf == expected_leaf
            checks.append(
                {"case": "repeat_preserves_renewed_certificate", "status": "PASS"}
            )
            module = owner.replace("-", "_") + (
                ".environment" if index == 0 else ".storage"
            )
            program = (
                "import platform; assert platform.python_version() == '3.13.7'; "
                "import importlib,os; "
                "owner_module=importlib.import_module("
                "os.environ['QUALIFIED_SQL_MODULE']); "
                "assert owner_module.__file__.startswith('/qualified-source/'); "
                "from sqlalchemy import create_engine,text; "
                "import sqlalchemy,psycopg; "
                "assert sqlalchemy.__version__ == '2.0.43'; "
                "assert psycopg.__version__ == '3.2.9'; "
                "engine=create_engine(owner_module.database_url(),"
                "hide_parameters=True); "
                "connection=engine.connect(); "
                "row=connection.execute(text('SELECT ssl,client_dn FROM pg_stat_ssl "
                "WHERE pid=pg_backend_pid()')).one(); "
                "assert row[0] is True and "
                "'CN='+os.environ['QUALIFIED_SQL_USER'] in row[1]; "
                "connection.close(); engine.dispose(); print('SOURCE_SQL_PASS')"
            )
            credential_volume = model["volumes"][owner + "-database-client-identity"][
                "name"
            ]
            response = docker(
                "run",
                "--rm",
                "--network",
                client_network,
                "--user",
                "10001:10001",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--add-host",
                hostname + ":" + gateway,
                "--mount",
                f"type=volume,source={credential_volume},target={directory},readonly",
                "--mount",
                f"type=bind,source={source / 'src'},target=/qualified-source,readonly",
                "-e",
                "PYTHONPATH=/qualified-source",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "QUALIFIED_SQL_MODULE=" + module,
                "-e",
                "QUALIFIED_SQL_USER=" + user,
                "-e",
                env_prefix + "ENVIRONMENT=production",
                "-e",
                env_prefix + "DATABASE_URL_FILE=" + directory + "/url",
                "-e",
                env_prefix + "DATABASE_USER=" + user,
                "-e",
                env_prefix + "DATABASE_NAME=" + user,
                "--entrypoint",
                "python",
                client_image,
                "-c",
                program,
            )
            assert response.stdout.strip() == "SOURCE_SQL_PASS"
            report["owners"][-1]["client_image"] = client_image
            report["owners"][-1]["client_source_mode"] = (
                "current read-only sources over owner image"
            )
            checks.append({"case": "owner_source_locked_driver_sql", "status": "PASS"})
            missing_key = identity / "server.key"
            saved_key = case / "saved-server.key"
            missing_key.rename(saved_key)
            try:
                rejected = docker(
                    *command,
                    "run",
                    "--rm",
                    "--no-deps",
                    owner + "-database-identity-preparer",
                    check=False,
                )
                assert rejected.returncode != 0
            finally:
                saved_key.rename(missing_key)
            assert sql("SELECT 1", native_identity=True).returncode == 0
            checks.append(
                {
                    "case": "incomplete_server_identity_preserves_active_pair",
                    "status": "PASS",
                }
            )
            linked_key = client_input / "client.key"
            saved_client_key = case / "saved-client.key"
            linked_key.rename(saved_client_key)
            linked_key.symlink_to(saved_client_key)
            try:
                rejected = docker(
                    *command,
                    "run",
                    "--rm",
                    "--no-deps",
                    owner + "-database-client-identity-preparer",
                    check=False,
                )
                assert rejected.returncode != 0
            finally:
                linked_key.unlink()
                saved_client_key.rename(linked_key)
            assert sql("SELECT 1", native_identity=True).returncode == 0
            checks.append(
                {"case": "symlink_client_identity_rejected", "status": "PASS"}
            )
            for name, change, expected in (
                ("plaintext", {"PGSSLMODE": "disable"}, "pg_hba.conf rejects"),
                (
                    "missing_client",
                    {
                        "PGSSLCERT": "/identity/missing.crt",
                        "PGSSLKEY": "/identity/missing.key",
                    },
                    "client certificate",
                ),
                (
                    "foreign_client",
                    {
                        "PGSSLCERT": "/identity/foreign-client.crt",
                        "PGSSLKEY": "/identity/foreign-client.key",
                    },
                    "tlsv1 alert unknown ca",
                ),
                (
                    "wrong_cn",
                    {
                        "PGSSLCERT": "/identity/wrong-cn.crt",
                        "PGSSLKEY": "/identity/wrong-cn.key",
                    },
                    "password authentication failed",
                ),
                (
                    "wrong_hostname",
                    {"PGHOST": "wrong.database.test"},
                    "does not match host name",
                ),
                (
                    "wrong_ca",
                    {"PGSSLROOTCERT": "/identity/foreign-ca.crt"},
                    "certificate verify failed",
                ),
                (
                    "wrong_password",
                    {"PGPASSFILE": "/identity/wrong-password"},
                    "password authentication failed",
                ),
            ):
                negative = sql("SELECT 1", changes=change)
                assert negative.returncode != 0 and expected in negative.stderr, (
                    name,
                    negative.stderr,
                )
                checks.append({"case": name, "status": "PASS"})
                if name == "wrong_cn":
                    logs = docker("logs", container).stderr
                    assert "CN mismatch" in logs
                    checks[-1]["server_reason"] = "CN mismatch"
            assert (
                sql(
                    "CREATE TABLE transport_probe (id integer PRIMARY KEY); "
                    "INSERT INTO transport_probe VALUES (1)"
                ).returncode
                == 0
            )
            fallback = sql(
                "SELECT 1",
                changes={
                    "PGHOST": ",".join([hostname] * 3),
                    "PGPORT": f"1,2,{port}",
                },
            )
            assert fallback.returncode == 0 and fallback.stdout.strip() == "1", (
                fallback.stderr
            )
            checks.append({"case": "libpq_multiple_ports_fallback", "status": "PASS"})
            assert (
                sql("ALTER SYSTEM SET default_transaction_read_only = 'on'").returncode
                == 0
            )
            assert sql("SELECT pg_reload_conf()").returncode == 0
            readonly = sql("SELECT 1")
            deadline = time.monotonic() + 5
            while readonly.returncode == 0 and time.monotonic() < deadline:
                time.sleep(0.1)
                readonly = sql("SELECT 1")
            assert readonly.returncode != 0 and "read-only" in readonly.stderr
            docker(
                "exec",
                "-e",
                "PGOPTIONS=-c default_transaction_read_only=off",
                container,
                "psql",
                "-U",
                user,
                "-d",
                user,
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "ALTER SYSTEM RESET default_transaction_read_only",
            )
            docker(
                "exec",
                "-e",
                "PGOPTIONS=-c default_transaction_read_only=off",
                container,
                "psql",
                "-U",
                user,
                "-d",
                user,
                "-c",
                "SELECT pg_reload_conf()",
            )
            writable = sql("SELECT 1")
            deadline = time.monotonic() + 5
            while writable.returncode != 0 and time.monotonic() < deadline:
                time.sleep(0.1)
                writable = sql("SELECT 1")
            assert writable.returncode == 0
            checks.append(
                {"case": "libpq_read_write_selector_rejects_readonly", "status": "PASS"}
            )
            original_id = container
            docker(*command, "stop", role)
            docker(*command, "up", "-d", "--no-deps", "--force-recreate", role)
            assert docker(*command, "ps", "-q", role).stdout.strip() != original_id
            preserved: subprocess.CompletedProcess[str] | None = None
            for _attempt in range(30):
                preserved = sql("SELECT id FROM transport_probe")
                if preserved.returncode == 0:
                    break
                time.sleep(1)
            assert preserved is not None
            assert preserved.returncode == 0 and preserved.stdout.strip() == "1"
            checks.append({"case": "recreate_preserves_database", "status": "PASS"})
        report["status"] = "PASS"
    finally:
        for command in reversed(projects):
            docker(*command, "down", "--volumes", "--remove-orphans")
        docker("network", "rm", client_network)
        added_images = (
            set(docker("image", "ls", "-aq", "--no-trunc").stdout.split())
            - baseline_images
        )
        for image in added_images:
            docker("image", "rm", image)
        report["after"] = inventory()
        report["cleanup_pass"] = report["after"] == before
        report["image_baseline_preserved"] = (
            set(docker("image", "ls", "-aq", "--no-trunc").stdout.split())
            == baseline_images
        )
        write(args.evidence / "result.json", json.dumps(report, indent=2) + "\n")
    assert report["cleanup_pass"] and report["image_baseline_preserved"]
    return report


def main() -> int:
    if not __debug__:
        raise RuntimeError("QUALIFICATION_REQUIRES_ASSERTIONS")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-engine-id", required=True)
    parser.add_argument("--pms-image", required=True)
    parser.add_argument("--client-images", type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=False)
    os.umask(0o077)
    started = time.monotonic()
    report = qualify(args)
    print(
        json.dumps(
            {
                "status": report["status"],
                "owners": len(report["owners"]),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "report": str(args.evidence / "result.json"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
