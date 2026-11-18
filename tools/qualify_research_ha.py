#!/usr/bin/env python3
"""Qualify six owner migrators against a disposable native PostgreSQL HA fixture.

This source/image-overlay component test does not bypass platform release preflight,
issue production credentials, start application workers, or resume domain queues.
"""

from __future__ import annotations

import argparse
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any
from urllib.parse import quote

INFRA: Path
DRP: Path
ENGINE: str
OUT: Path
SCOPE: str
IMAGES: Path
PG_IMAGE: str
report: dict[str, Any]
OWNERS = (
    ("policy-management", "research-management", "PMS"),
    ("discovery-scope", "research-management", "DSC"),
    ("zone-ingestion", "discovery-engine", "ZIS"),
    ("base-screening", "discovery-engine", "BSS"),
    ("advance-screening", "discovery-engine", "ASC"),
    ("deep-screening", "discovery-engine", "DSS"),
)

PROBE = r"""
import importlib
import json
import os
from pathlib import Path
import platform
import sys

import alembic
from alembic.script import ScriptDirectory
import psycopg
import sqlalchemy
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import OperationalError

owner, phase = sys.argv[1:]
role = owner.replace('-', '_')
module_name = {
    'policy-management': 'policy_management.environment',
    'discovery-scope': 'discovery_scope.storage',
    'zone-ingestion': 'zone_ingestion.schema',
    'base-screening': 'base_screening.environment',
    'advance-screening': 'advance_screening.environment',
    'deep-screening': 'deep_screening.database',
}[owner]
module = importlib.import_module(module_name)
assert Path(module.__file__).is_relative_to('/work/src')
if owner == 'base-screening':
    value = module.require_setting('AELEV_BSS_DATABASE_URL')
elif owner == 'zone-ingestion':
    value = Path(os.environ['AELEV_ZIS_DATABASE_URL_FILE']).read_text().strip()
else:
    value = module.database_url()
url = make_url(value)
engine = create_engine(url)
expected_head = ScriptDirectory('/work/alembic').get_current_head()
with engine.begin() as connection:
    assert connection.execute(text('SELECT current_database(),current_user,pg_is_in_recovery()')).one() == (role, role, False)
    assert connection.execute(text('SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()')).scalar_one() is True
    assert connection.execute(text('SHOW synchronous_commit')).scalar_one() == 'on'
    assert not any(connection.execute(text('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user')).one())
    revision = connection.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
    assert revision == expected_head
    port = connection.execute(text('SELECT inet_server_port()')).scalar_one()
    if phase == 'initial':
        connection.execute(text('CREATE TABLE qa_ha_marker (id integer PRIMARY KEY, value text NOT NULL)'))
        connection.execute(text("INSERT INTO qa_ha_marker VALUES (1,'retained')"))
    assert connection.execute(text('SELECT value FROM qa_ha_marker WHERE id=1')).scalar_one() == 'retained'
engine.dispose()
denied = 0
others = () if phase == 'initial' else ('policy_management', 'discovery_scope', 'zone_ingestion', 'base_screening', 'advance_screening', 'deep_screening')
for other in others:
    if other == role:
        continue
    foreign = create_engine(url.set(database=other))
    try:
        with foreign.connect():
            raise AssertionError('FOREIGN_DATABASE_ACCESS_ALLOWED')
    except OperationalError as error:
        assert getattr(error.orig, 'sqlstate', None) == '42501' or 'permission denied for database' in str(error.orig)
        denied += 1
    finally:
        foreign.dispose()
assert denied == (0 if phase == 'initial' else 5)
result = {'revision':revision,'expected_head':expected_head,'python':platform.python_version(),'uid':os.getuid(),'sqlalchemy':sqlalchemy.__version__,'psycopg':psycopg.__version__,'alembic':alembic.__version__,'foreign_databases_denied':denied,'server_port':port,'source_module':module_name,'phase':phase}
assert result['python']=='3.13.7' and result['uid']==10001
assert result['sqlalchemy']=='2.0.43' and result['psycopg']=='3.2.9' and result['alembic']=='1.16.5'
print(json.dumps(result))
"""


def run(
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 180,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout
    )
    with (OUT / "commands.private.jsonl").open("a") as log:
        log.write(
            json.dumps(
                {
                    "argv": args,
                    "returncode": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            + "\n"
        )
    if check and result.returncode:
        raise RuntimeError(f"COMMAND_FAILED_{result.returncode}")
    return result


def docker(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return run("docker", *args, **kwargs)


def inventory() -> dict[str, list[str]]:
    return {
        name: sorted(set(docker(*args).stdout.split()))
        for name, args in {
            "containers": ("ps", "-aq", "--no-trunc"),
            "volumes": ("volume", "ls", "-q"),
            "networks": ("network", "ls", "-q", "--no-trunc"),
            "images": ("image", "ls", "-aq", "--no-trunc"),
        }.items()
    }


def private(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o600)


def client(
    owner: str,
    group: str,
    prefix: str,
    image: str,
    volume: str,
    network: str,
    gateway: str,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    directory = DRP / "services" / group / owner
    return docker(
        "run",
        "--rm",
        "--name",
        SCOPE + "-" + owner + "-" + secrets.token_hex(4),
        "--network",
        network,
        "--read-only",
        "--tmpfs",
        "/run/aelev-qualification:mode=0700,uid=10001,gid=10001",
        "--env",
        "TMPDIR=/run/aelev-qualification",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--label",
        "io.aelev.qualification=" + SCOPE,
        *[a for n in range(1, 4) for a in ("--add-host", f"postgresql-{n}:{gateway}")],
        "--volume",
        str(directory) + ":/work:ro",
        "--volume",
        volume + ":/run/secrets/database:ro",
        "--workdir",
        "/work",
        "--env",
        "PYTHONPATH=/work/src",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        f"AELEV_{prefix}_DATABASE_URL_FILE=/run/secrets/database/url",
        "--entrypoint",
        "python",
        image,
        *args,
        check=check,
    )


def main() -> None:
    assert docker("info", "--format", "{{.ID}}").stdout.strip() == ENGINE
    before = inventory()
    assert (
        not before["containers"] and not before["volumes"]
    ), "EMPTY_DISPOSABLE_ENGINE_REQUIRED"
    report.update(before=before)
    sql = OUT / "postgresql"
    sql.mkdir()
    for relative in [
        ".env.example",
        "prepare-tls.py",
        *[p.name for p in (INFRA / "postgresql").glob("compose*.yml")],
        "test/cluster-lifecycle.py",
        "test/ha_observation.py",
        "test/ha_cleanup.py",
    ]:
        target = sql / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(INFRA / "postgresql" / relative, target)
    source_paths = []
    for owner, group, _ in OWNERS:
        directory = DRP / "services" / group / owner
        source_paths.extend(
            directory / name for name in ("poetry.lock", "pyproject.toml")
        )
        for name in ("src", "alembic"):
            source_paths.extend(
                p
                for p in (directory / name).rglob("*")
                if p.is_file()
                and p.suffix in {".py", ".sql"}
                and "__pycache__" not in p.parts
            )
    report["infrastructure_fixture_sources"] = {
        p.relative_to(sql).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(sql.rglob("*"))
        if p.is_file()
    }
    report["postgresql_image"] = PG_IMAGE
    source_hashes = {
        p.relative_to(DRP).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(source_paths)
    }
    private(
        OUT / "source-hashes.json",
        json.dumps(source_hashes, sort_keys=True, indent=2) + "\n",
    )
    report["source_hashes_sha256"] = hashlib.sha256(
        (OUT / "source-hashes.json").read_bytes()
    ).hexdigest()
    report["qualifier_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report["probe_sha256"] = hashlib.sha256(PROBE.encode()).hexdigest()
    images = json.loads(IMAGES.read_text())
    expected_arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    for image in [PG_IMAGE, *images.values()]:
        metadata = json.loads(docker("image", "inspect", image).stdout)[0]
        assert (
            metadata["Os"] == "linux" and metadata["Architecture"] == expected_arch
        ), "NATIVE_LINUX_IMAGE_REQUIRED"
    pgimage = PG_IMAGE
    env = dict(
        line.split("=", 1)
        for line in (sql / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    )
    p = "AELEV_INFRASTRUCTURE_POSTGRESQL_"
    for key, value in list(env.items()):
        if "aelev-infrastructure-postgresql" in value:
            env[key] = value.replace("aelev-infrastructure-postgresql", SCOPE)
    env.update(
        {
            p + "COMPOSE_PROJECT": SCOPE,
            p + "CLUSTER": SCOPE,
            p + "IMAGE": pgimage,
            p + "FENCING_IMAGE": pgimage,
            p + "FENCING_SECRET_GID": str(os.getgid()),
            p + "FENCING_DOCKER_SOCKET": "/run/docker.sock",
        }
    )
    private(sql / ".env", "".join(k + "=" + v + "\n" for k, v in env.items()))
    run(sys.executable, str(sql / "prepare-tls.py"), cwd=sql)
    for path in (sql / "secrets/fencing").iterdir():
        path.chmod(0o640)
    (sql / "secrets/fencing").chmod(0o750)
    spec = importlib.util.spec_from_file_location(
        "ha_fixture", sql / "test/cluster-lifecycle.py"
    )
    assert spec is not None and spec.loader is not None
    ha = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ha)
    volumes = []
    network = SCOPE + "-clients"
    try:
        docker(
            "network", "create", "--label", "io.aelev.qualification=" + SCOPE, network
        )
        gateway = json.loads(docker("network", "inspect", network).stdout)[0]["IPAM"][
            "Config"
        ][0]["Gateway"]
        env[p + "BIND"] = gateway
        private(sql / ".env", "".join(k + "=" + v + "\n" for k, v in env.items()))
        ha.compose(
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "180",
        )
        writer = ha.wait_writer()
        ha.wait_synchronous_quorum(writer)
        ha.compose(
            "exec",
            "-T",
            f"postgresql-{writer}",
            "python",
            "-m",
            "aelev_postgresql",
            "verify",
        )
        report["initial_writer"] = writer
        report["initial_quorum"] = ha.synchronous_quorum(writer)
        for owner, group, prefix in OWNERS:
            role = owner.replace("-", "_")
            directory = OUT / owner
            directory.mkdir()
            password = secrets.token_urlsafe(24) + "@% /:"
            ca = sql / "secrets/issuer/postgresql.crt"
            cakey = sql / "secrets/issuer/postgresql.key"
            run(
                "openssl",
                "req",
                "-new",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(directory / "client.key"),
                "-out",
                str(directory / "client.csr"),
                "-subj",
                "/CN=" + role,
            )
            private(directory / "client.ext", "extendedKeyUsage=clientAuth\n")
            run(
                "openssl",
                "x509",
                "-req",
                "-in",
                str(directory / "client.csr"),
                "-CA",
                str(ca),
                "-CAkey",
                str(cakey),
                "-set_serial",
                str(secrets.randbits(120)),
                "-days",
                "2",
                "-out",
                str(directory / "client.crt"),
                "-extfile",
                str(directory / "client.ext"),
            )
            shutil.copyfile(ca, directory / "ca.crt")
            uri = f"postgresql+psycopg://{role}:{quote(password, safe='')}@/{role}?host=postgresql-1,postgresql-2,postgresql-3&port=15432,25432,35432&target_session_attrs=read-write&sslmode=verify-full&sslrootcert=/run/secrets/database/ca.crt&sslcert=/run/secrets/database/client.crt&sslkey=/run/secrets/database/client.key&connect_timeout=3"
            private(directory / "url", uri + "\n")
            provision_env = dict(os.environ)
            provision_env.update(
                {
                    p + "PROVISION_DATABASE": role,
                    p + "PROVISION_ROLE": role,
                    p + "PROVISION_PASSWORD": password,
                }
            )
            provision = [
                "docker",
                "compose",
                "--env-file",
                str(sql / ".env"),
                "-f",
                str(sql / "compose.yml"),
                "--profile",
                "provision",
                "run",
                "--rm",
                "--no-deps",
            ]
            for key in ("PROVISION_DATABASE", "PROVISION_ROLE", "PROVISION_PASSWORD"):
                provision += ["-e", p + key]
            provision += ["database-provisioner"]
            for _ in range(2):
                run(*provision, cwd=sql, env=provision_env)
            volume = SCOPE + "-" + owner
            volumes.append(volume)
            docker(
                "volume", "create", "--label", "io.aelev.qualification=" + SCOPE, volume
            )
            install = (
                "from pathlib import Path; import shutil,os; d=Path('/identity'); os.chown(d,10001,10001); os.chmod(d,0o700); "
                + "\nfor n in ('url','ca.crt','client.crt','client.key'):\n p=d/n; shutil.copyfile(Path('/input')/n,p); os.chown(p,10001,10001); os.chmod(p,0o600)"
            )
            docker(
                "run",
                "--rm",
                "--name",
                SCOPE + "-" + owner + "-identity",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "DAC_OVERRIDE",
                "--cap-add",
                "FOWNER",
                "--user",
                "0:0",
                "--label",
                "io.aelev.qualification=" + SCOPE,
                "--volume",
                str(directory) + ":/input:ro",
                "--volume",
                volume + ":/identity",
                "--entrypoint",
                "python",
                images[owner],
                "-c",
                install,
            )
            if owner == "advance-screening":
                arguments = ("-m", "advance_screening.runtime", "migrate")
            elif owner == "base-screening":
                arguments = ("-m", "base_screening.schema_release", "upgrade")
            else:
                arguments = (
                    "-m",
                    "alembic",
                    "-c",
                    "/work/alembic.ini",
                    "upgrade",
                    "head",
                )
            row = {"owner": owner, "image": images[owner], "provision_repeat": "PASS"}
            report["owners"].append(row)
            result = client(
                owner,
                group,
                prefix,
                images[owner],
                volume,
                network,
                gateway,
                *arguments,
                check=False,
            )
            row["migration_exit_code"] = result.returncode
            row["percent_interpolation_failure"] = (
                "invalid interpolation syntax" in result.stderr
            )
            print(
                json.dumps(
                    {
                        "owner": owner,
                        "migration_exit_code": result.returncode,
                        "percent_interpolation_failure": row[
                            "percent_interpolation_failure"
                        ],
                    }
                ),
                flush=True,
            )
            if result.returncode:
                continue
            repeated = client(
                owner,
                group,
                prefix,
                images[owner],
                volume,
                network,
                gateway,
                *arguments,
                check=False,
            )
            assert repeated.returncode == 0
            row["migration_repeat"] = "PASS"
            result = client(
                owner,
                group,
                prefix,
                images[owner],
                volume,
                network,
                gateway,
                "-c",
                PROBE,
                owner,
                "initial",
            )
            row.update(json.loads(result.stdout))
        if any(row["migration_exit_code"] for row in report["owners"]):
            raise RuntimeError("OWNER_MIGRATION_FAILED")
        for owner, group, prefix in OWNERS:
            result = client(
                owner,
                group,
                prefix,
                images[owner],
                SCOPE + "-" + owner,
                network,
                gateway,
                "-c",
                PROBE,
                owner,
                "after-migrations",
            )
            report.setdefault("isolation_observations", []).append(
                {"owner": owner, **json.loads(result.stdout)}
            )
        ha.compose("stop", f"postgresql-{writer}")
        successor = ha.wait_writer(excluded=writer)
        ha.wait_synchronous_quorum(successor)
        report["failover_writer"] = successor
        report["failover_quorum"] = ha.synchronous_quorum(successor)
        for owner, group, prefix in OWNERS:
            result = client(
                owner,
                group,
                prefix,
                images[owner],
                SCOPE + "-" + owner,
                network,
                gateway,
                "-c",
                PROBE,
                owner,
                "after-failover",
            )
            observation = json.loads(result.stdout)
            assert (
                observation["server_port"]
                != report["owners"][[r[0] for r in OWNERS].index(owner)]["server_port"]
            )
            report.setdefault("failover_observations", []).append(
                {"owner": owner, **observation}
            )
        ha.compose("start", f"postgresql-{writer}")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = ha.roles()
            if len(state) == 3 and state.get(writer) is True:
                break
            time.sleep(2)
        else:
            raise RuntimeError("OLD_PRIMARY_DID_NOT_REJOIN_AS_REPLICA")
        report["returned_roles"] = state
        ha.compose("stop")
        ha.compose("start", "--wait", "--wait-timeout", "180")
        final_writer = ha.wait_writer()
        ha.wait_synchronous_quorum(final_writer)
        report["restart_writer"] = final_writer
        report["restart_quorum"] = ha.synchronous_quorum(final_writer)
        for owner, group, prefix in OWNERS:
            result = client(
                owner,
                group,
                prefix,
                images[owner],
                SCOPE + "-" + owner,
                network,
                gateway,
                "-c",
                PROBE,
                owner,
                "after-restart",
            )
            report.setdefault("restart_observations", []).append(
                {"owner": owner, **json.loads(result.stdout)}
            )
        report["status"] = "PASS"
    finally:
        ha.compose("down", "--volumes", "--remove-orphans", check=False)
        for volume in volumes:
            docker("volume", "rm", volume, check=False)
        docker("network", "rm", network, check=False)
        report["after"] = inventory()
        report["baseline_preserved"] = before == report["after"]
        assert report["baseline_preserved"], "ENGINE_BASELINE_CHANGED"


def cli() -> int:
    global INFRA, DRP, ENGINE, OUT, SCOPE, IMAGES, PG_IMAGE, report
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--infrastructure-source", type=Path, required=True)
    parser.add_argument("--client-images", type=Path, required=True)
    parser.add_argument("--postgresql-image", required=True)
    parser.add_argument("--expected-engine-id", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    assert platform.python_version() == "3.13.7", "PINNED_OPERATOR_PYTHON_REQUIRED"
    DRP, INFRA, IMAGES, OUT = [
        p.resolve()
        for p in (
            args.root,
            args.infrastructure_source,
            args.client_images,
            args.evidence,
        )
    ]
    assert DRP.is_dir() and INFRA.is_dir() and IMAGES.is_file()
    assert not any(
        OUT.is_relative_to(p) or p.is_relative_to(OUT) for p in (DRP, INFRA)
    ), "EVIDENCE_OUTSIDE_SOURCES_REQUIRED"
    images = json.loads(IMAGES.read_text())
    assert set(images) == {owner for owner, _, _ in OWNERS}, "SIX_OWNER_IMAGES_REQUIRED"
    assert all(
        isinstance(value, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", value)
        for value in [args.postgresql_image, *images.values()]
    ), "IMMUTABLE_LOCAL_IMAGE_IDS_REQUIRED"
    ENGINE, PG_IMAGE = args.expected_engine_id, args.postgresql_image
    SCOPE = "drp-research-ha-" + secrets.token_hex(4)
    OUT.mkdir(mode=0o700)
    report = {
        "status": "FAIL",
        "scope": SCOPE,
        "owners": [],
        "qualification": "RESEARCH_SQL_HA_COMPONENT",
        "platform_admission": False,
        "queue_resume": False,
        "openai_calls": 0,
        "physical_multi_host_proof": False,
    }
    started = time.monotonic()
    code = 0
    try:
        main()
    except BaseException as error:
        report["status"] = "FAIL"
        report["error_type"] = type(error).__name__
        report["error_code"] = "QUALIFICATION_FAILED"
        code = 2
    finally:
        report["seconds"] = round(time.monotonic() - started, 3)
        (OUT / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {"status": report["status"], "code": code, "platform_admission": False}
        ),
        flush=True,
    )
    return code


if __name__ == "__main__":
    raise SystemExit(cli())
