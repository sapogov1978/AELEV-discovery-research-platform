#!/usr/bin/env python3
"""Qualify canonical owner SQL tasks through the existing common installer APIs.

Requires a disposable native Linux Engine, root operator with a private native
workspace visible at the same path to that Engine, and six existing owner images.
This bounded SQL qualification does not perform root release admission or E2E.
"""

from __future__ import annotations
import argparse
import re
from typing import Any
from pathlib import Path
import importlib.util
import json
import os
import platform
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from urllib.parse import quote

import platform_workflow as workflow

DRP: Path
INFRA: Path
OUT: Path
IMAGES: Path
ENGINE: str
PG_IMAGE: str
DOCKER_CONFIG: str
SCOPE: str
BEFORE: dict[str, set[str]] | None = None
P = "AELEV_INFRASTRUCTURE_POSTGRESQL_"
OWNERS = (
    ("policy-management", "research-management", "PMS"),
    ("discovery-scope", "research-management", "DSC"),
    ("zone-ingestion", "discovery-engine", "ZIS"),
    ("base-screening", "discovery-engine", "BSS"),
    ("advance-screening", "discovery-engine", "ASC"),
    ("deep-screening", "discovery-engine", "DSS"),
)
ROLE_PROBE = """
import json
with connection() as c:
    rows = c.execute(
        "SELECT rolname,oid::text,xmin::text FROM pg_authid "
        "WHERE rolname = ANY(%s) ORDER BY rolname", (resources,)
    ).fetchall()
    print(json.dumps(rows))
"""
REVISION_PROBE = """
import json
with connection(database) as c:
    print(json.dumps({
        "database": c.execute("SELECT current_database()").fetchone()[0],
        "revisions": [r[0] for r in c.execute("SELECT version_num FROM alembic_version").fetchall()],
    }))
"""


def save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")
    path.chmod(0o600)


def private(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    path.chmod(0o600)


def run(
    *args: str, cwd: Path | None = None, check: bool = True, timeout: int = 300
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, timeout=timeout
    )
    with (OUT / "commands.private.jsonl").open("a") as f:
        f.write(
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
        raise RuntimeError("QUALIFICATION_COMMAND_FAILED_" + str(result.returncode))
    return result


def docker(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return run("docker", *args, **kwargs)


def inventory() -> dict[str, set[str]]:
    return {
        name: set(docker(*cmd).stdout.split())
        for name, cmd in {
            "containers": ("ps", "-aq", "--no-trunc"),
            "volumes": ("volume", "ls", "-q"),
            "networks": ("network", "ls", "-q", "--no-trunc"),
        }.items()
    }


def envfile(path: Path) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in path.read_text().splitlines()
        if line and not line.startswith("#")
    )


def envtext(value: dict[str, str]) -> str:
    return "".join(k + "=" + v + "\n" for k, v in value.items())


def manifest(root: Path) -> dict[str, Any]:
    return {
        "files": {
            p.relative_to(root).as_posix(): {"sha256": workflow.preflight.sha(p)}
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }
    }


def main() -> dict[str, Any]:
    global BEFORE
    assert docker("info", "--format", "{{.ID}}").stdout.strip() == ENGINE
    before = inventory()
    BEFORE = before
    assert not before["containers"] and not before["volumes"]
    save(OUT / "baseline.json", {k: sorted(v) for k, v in before.items()})
    report = {
        "scope": SCOPE,
        "platform_preflight_exercised": False,
        "source_release_admission_exercised": False,
        "inference_requested": False,
        "queue_resume_issued": False,
    }
    report["qualifier_sha256"] = workflow.preflight.sha(Path(__file__))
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
    env = envfile(sql / ".env.example")
    env = {
        k: v.replace("aelev-infrastructure-postgresql", SCOPE) for k, v in env.items()
    }
    env.update(
        {
            P + "COMPOSE_PROJECT": SCOPE,
            P + "CLUSTER": SCOPE,
            P + "IMAGE": PG_IMAGE,
            P + "FENCING_IMAGE": PG_IMAGE,
            P + "FENCING_SECRET_GID": "0",
            P + "FENCING_DOCKER_SOCKET": "/run/docker.sock",
        }
    )
    network = SCOPE + "-clients"
    docker("network", "create", "--label", "io.aelev.qualification=" + SCOPE, network)
    gateway = json.loads(docker("network", "inspect", network).stdout)[0]["IPAM"][
        "Config"
    ][0]["Gateway"]
    env[P + "BIND"] = gateway
    private(sql / ".env", envtext(env))
    run(sys.executable, str(sql / "prepare-tls.py"), cwd=sql)
    for n in range(1, 4):
        directory = sql / f"secrets/node-{n}"
        private(
            directory / "server.extensions",
            f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth,clientAuth\nsubjectAltName=DNS:postgresql-{n},DNS:localhost,IP:127.0.0.1,IP:{gateway}\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n",
        )
        run(
            "openssl",
            "req",
            "-new",
            "-key",
            str(directory / "server.key"),
            "-subj",
            f"/CN=postgresql-{n}",
            "-out",
            str(directory / "server.csr"),
        )
        run(
            "openssl",
            "x509",
            "-req",
            "-in",
            str(directory / "server.csr"),
            "-CA",
            str(sql / "secrets/issuer/postgresql.crt"),
            "-CAkey",
            str(sql / "secrets/issuer/postgresql.key"),
            "-set_serial",
            str(secrets.randbits(120)),
            "-days",
            "2",
            "-sha256",
            "-extfile",
            str(directory / "server.extensions"),
            "-out",
            str(directory / "server.crt"),
        )
    for path in (sql / "secrets/fencing").iterdir():
        path.chmod(0o640)
    (sql / "secrets/fencing").chmod(0o750)
    spec = importlib.util.spec_from_file_location(
        "ha_fixture", sql / "test/cluster-lifecycle.py"
    )
    assert spec is not None and spec.loader is not None
    ha = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ha)
    roots = {"infrastructure": INFRA, "research-platform": DRP}
    expected_arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    context = workflow.Context(
        lock={"sources": []},
        inventory={
            "mode": "local",
            "nodes": [
                {
                    "id": "node-local",
                    "platform": "linux/" + expected_arch,
                    "executor": {"kind": "local", "reference": "operator:local"},
                }
            ],
            "instances": [],
        },
        roots=roots,
        manifests={name: manifest(root) for name, root in roots.items()},
        catalogs={
            name: json.loads((root / "deployment-catalog.json").read_text())
            for name, root in roots.items()
        },
    )
    images = json.loads(IMAGES.read_text())
    for image in [PG_IMAGE, *images.values()]:
        metadata = json.loads(docker("image", "inspect", image).stdout)[0]
        assert (
            metadata["Os"] == "linux" and metadata["Architecture"] == expected_arch
        ), "NATIVE_IMAGES_REQUIRED"
        if image != PG_IMAGE:
            assert (
                metadata["Config"]["User"].split(":", 1)[0] == "10001"
            ), "NONROOT_OWNER_IMAGE_REQUIRED"
    artifacts = OUT / "artifacts"
    preparations: dict[str, Any] = {}
    configurations: dict[str, str] = {}
    steps: list[dict[str, Any]] = []

    def configuration(
        name: str,
        role: str,
        owner: str,
        recipes: list[str],
        values: dict[str, str],
        files: dict[str, tuple[Path, int]],
    ) -> tuple[str, str]:
        project = SCOPE + "-" + name
        workspace = artifacts / name
        source_env = OUT / "inputs" / name / "environment"
        private(source_env, envtext(values))
        template = OUT / "inputs" / name / "template.json"
        save(
            template,
            {
                "recipes": [owner + "/" + r for r in recipes],
                "project_directory": str(workspace),
                "env_file": str(workspace / ".env"),
                "project": project,
                "inputs": {str(workspace / ".env"): workflow.preflight.sha(source_env)},
                "configuration_sha256": None,
            },
        )
        ref = "config:" + name
        configurations[ref] = str(template)
        preparations[ref] = {
            "node": "node-local",
            "role": role,
            "environment_file": str(source_env),
            "private_files": {
                dest: {
                    "source": str(src),
                    "sha256": workflow.preflight.sha(src),
                    "mode": mode,
                }
                for dest, (src, mode) in files.items()
            },
        }
        return ref, "sha256:" + workflow.preflight.sha(template)

    def task(
        name: str, role: str, image: str, ref: str, checksum: str, needs: list[str]
    ) -> None:
        steps.append(
            {
                "id": name,
                "action": "task",
                "node": "node-local",
                "role": role,
                "image": image,
                "configuration_ref": ref,
                "configuration_sha256": checksum,
                "needs": needs,
            }
        )

    for index, (owner, group, prefix) in enumerate(OWNERS):
        resource = owner.replace("-", "_")
        identity = OUT / "inputs" / owner / "database"
        identity.mkdir(parents=True)
        password = secrets.token_urlsafe(24) + "@% /:"
        run(
            "openssl",
            "req",
            "-new",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=" + resource,
            "-keyout",
            str(identity / "client.key"),
            "-out",
            str(identity / "client.csr"),
        )
        private(identity / "client.ext", "extendedKeyUsage=clientAuth\n")
        run(
            "openssl",
            "x509",
            "-req",
            "-in",
            str(identity / "client.csr"),
            "-CA",
            str(sql / "secrets/issuer/postgresql.crt"),
            "-CAkey",
            str(sql / "secrets/issuer/postgresql.key"),
            "-set_serial",
            str(secrets.randbits(120)),
            "-days",
            "2",
            "-out",
            str(identity / "client.crt"),
            "-extfile",
            str(identity / "client.ext"),
        )
        shutil.copyfile(sql / "secrets/issuer/postgresql.crt", identity / "ca.crt")
        path = (
            "/run/secrets/database-client"
            if prefix == "PMS"
            else "/run/secrets/database"
        )
        uri = f"postgresql+psycopg://{resource}:{quote(password, safe='')}@/{resource}?host={gateway},{gateway},{gateway}&port=15432,25432,35432&target_session_attrs=read-write&sslmode=verify-full&sslrootcert={path}/ca.crt&sslcert={path}/client.crt&sslkey={path}/client.key&connect_timeout=3"
        private(identity / "url", uri + "\n")
        private(identity / "password", password + "\n")
        pgvalues = dict(env)
        pgvalues.update(
            {
                P + "COMPOSE_PROJECT": SCOPE + "-provision-" + owner,
                P + "NETWORK": SCOPE + "-provision-" + owner,
                P + "PROVISION_DATABASE": resource,
                P + "PROVISION_ROLE": resource,
                **{P + f"NODE_{n}_HOST": gateway for n in range(1, 4)},
            }
        )
        pgfiles = {
            "secrets/admin/" + p.name: (p, 0o600)
            for p in (sql / "secrets/admin").iterdir()
            if p.is_file()
        }
        pgfiles["secrets/admin/provision-password"] = (identity / "password", 0o600)
        ref, checksum = configuration(
            "provision-" + owner,
            "platform-infrastructure/database-provisioner",
            "postgresql",
            ["compose.runtime.yml"],
            pgvalues,
            pgfiles,
        )
        provision = "provision-" + owner
        task(
            provision,
            "platform-infrastructure/database-provisioner",
            PG_IMAGE,
            ref,
            checksum,
            [],
        )
        ownerpath = "services/" + group + "/" + owner
        directory = DRP / ownerpath
        values = envfile(directory / ".env.example")
        op = "AELEV_" + prefix + "_"
        values.update(
            {
                op + "IMAGE": images[owner],
                op + "COMPOSE_PROJECT": SCOPE + "-" + owner,
                op + "SECRET_GID": "0",
                op + "DATABASE_SECRET_ROOT": "./secrets/database",
                op + "DATABASE_CLIENT_SECRET_ROOT": "./secrets/database",
                op + "DATABASE_NETWORK_SUBNET": f"10.230.{index}.0/24",
                op + "DATABASE_NETWORK": network,
                op + "DATA_NETWORK": network,
            }
        )
        for key in list(values):
            if key.endswith("MIGRATOR_IMAGE"):
                values[key] = images[owner]
        recipes = ["compose.source.yml" if prefix == "ASC" else "compose.yml"]
        if prefix in {"PMS", "DSC"}:
            recipes.append("deployment/compose.database-network.yml")
        ownerfiles = {
            "secrets/database/"
            + name: (identity / name, 0o640 if prefix in {"BSS", "ASC"} else 0o600)
            for name in ("url", "ca.crt", "client.crt", "client.key")
        }
        if prefix in {"BSS", "PMS"}:
            marker = OUT / "inputs" / owner / "telemetry-directory-marker"
            private(marker, "SQL-only qualification: no telemetry identity issued\n")
            ownerfiles["secrets/telemetry/client/.sql-only-marker"] = (marker, 0o640)
        role = "discovery-research-platform/" + owner + "-migrator"
        ref, checksum = configuration(
            owner, role, ownerpath, recipes, values, ownerfiles
        )
        previous = provision
        if prefix not in {"BSS", "ASC"}:
            preparer = owner + (
                "-database-client-identity-preparer"
                if prefix in {"PMS", "DSC"}
                else "-database-identity-preparer"
            )
            task(
                preparer,
                "discovery-research-platform/" + preparer,
                images[owner],
                ref,
                checksum,
                [previous],
            )
            previous = preparer
        task(owner + "-migration", role, images[owner], ref, checksum, [previous])

    save(OUT / "binding.json", {"kind": "local"})
    planfile = OUT / "workflow.json"
    save(
        planfile,
        {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:local": str(OUT / "binding.json")},
            "nodes": {
                "node-local": {
                    "source_roots": {name: str(root) for name, root in roots.items()},
                    "artifact_root": str(artifacts),
                    "journal_root": str(OUT / "node-journals"),
                    "environment": {
                        "DOCKER_HOST": "unix:///run/docker.sock",
                        "DOCKER_CONFIG": DOCKER_CONFIG,
                    },
                }
            },
            "configurations": configurations,
            "preparations": preparations,
            "steps": steps,
        },
    )
    plan = workflow.compile_plan(context, planfile)
    print(
        json.dumps(
            {
                "stage": "COMPILED",
                "tasks": len(plan.steps),
                "private_workspaces": len(preparations),
            }
        ),
        flush=True,
    )
    save(
        OUT / "prepare-result.json",
        workflow.run_plan(plan, OUT / "controller-state", prepare_only=True),
    )
    print(json.dumps({"stage": "PREPARED"}), flush=True)
    for step in plan.steps:
        template = plan.templates[step["configuration_ref"]]
        command = [
            "docker",
            "compose",
            "--project-name",
            template["project"],
            "--project-directory",
            template["project_directory"],
            "--env-file",
            template["env_file"],
            "--profile",
            "*",
        ]
        for recipe in template["recipes"]:
            command += ["--file", str(roots[step["source"]] / recipe)]
        model = json.loads(run(*command, "config", "--format", "json").stdout)
        selected = model["services"][step["role"].split("/", 1)[1]]
        for mount in selected.get("volumes", []):
            if mount["type"] == "bind":
                assert Path(mount["source"]).exists(), "FIXTURE_BIND_SOURCE_MISSING"
    ha.compose(
        "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180"
    )
    writer = ha.wait_writer()
    ha.wait_synchronous_quorum(writer)
    save(OUT / "apply-result.json", workflow.run_plan(plan, OUT / "controller-state"))
    print(json.dumps({"stage": "APPLIED"}), flush=True)
    resources = [o.replace("-", "_") for o, _, _ in OWNERS]
    query = "resources = " + repr(resources) + "\n" + ROLE_PROBE
    first = json.loads(ha.execute(writer, query).stdout)
    assert len(first) == 6
    save(OUT / "replay-result.json", workflow.run_plan(plan, OUT / "controller-state"))
    second = json.loads(ha.execute(writer, query).stdout)
    assert first == second, "REPLAY_CHANGED_DATABASE_ROLES"
    save(
        OUT / "status-result.json",
        workflow.run_plan(plan, OUT / "controller-state", observe_only=True),
    )
    observations_directory = OUT / "workspace-observations"
    observations_directory.mkdir(mode=0o700)
    workspace_observations = [
        {
            "reference": reference,
            "owner_result": workflow.configuration_call(
                plan, reference, "status", observations_directory
            ),
        }
        for reference in sorted(preparations)
    ]
    save(OUT / "workspace-observations.json", workspace_observations)
    altered = artifacts / "base-screening/.env"
    original = altered.read_bytes()
    altered.write_bytes(original + b"\n# deliberate qualification drift\n")
    try:
        selected_step = next(
            step for step in plan.steps if step["id"] == "base-screening-migration"
        )
        workflow.plan_owner_step(plan, selected_step, observations_directory)
    except workflow.WorkflowError as error:
        report["drift_refused"] = str(error)
    else:
        raise AssertionError("DRIFT_NOT_REFUSED")
    altered.write_bytes(original)
    observations = []
    for resource in resources:
        probe = "database = " + repr(resource) + "\n" + REVISION_PROBE
        observation = json.loads(ha.execute(writer, probe).stdout)
        assert (
            observation["database"] == resource and len(observation["revisions"]) == 1
        )
        observations.append(observation)
    report.update(
        status="PASS",
        tasks=len(plan.steps),
        preparations=len(preparations),
        role_versions_unchanged_on_replay=True,
        fresh_workspace_observations=len(workspace_observations),
        runtime_status_steps=0,
        native_owner_images=images,
        database_observations=observations,
        infrastructure_catalog_sha256=workflow.preflight.sha(
            INFRA / "deployment-catalog.json"
        ),
        research_catalog_sha256=workflow.preflight.sha(DRP / "deployment-catalog.json"),
    )
    save(OUT / "result.json", report)
    return report


def cleanup() -> bool:
    """Delete only new resources bearing this qualification's owner identity."""
    if BEFORE is None:
        return True
    assert docker("info", "--format", "{{.ID}}").stdout.strip() == ENGINE
    current = inventory()
    owned_volumes: set[str] = set()
    removals: list[tuple[tuple[str, ...], str]] = []
    for kind, inspect, remove in (
        ("containers", ("inspect",), ("rm", "--force")),
        ("volumes", ("volume", "inspect"), ("volume", "rm")),
        ("networks", ("network", "inspect"), ("network", "rm")),
    ):
        for identity in sorted(current[kind] - BEFORE[kind]):
            row = json.loads(docker(*inspect, identity).stdout)[0]
            labels = (
                row.get("Config", {}).get("Labels", {})
                if kind == "containers"
                else row.get("Labels", {})
            )
            labels = labels or {}
            project = labels.get("com.docker.compose.project", "")
            owned = (
                project == SCOPE
                or project.startswith(SCOPE + "-")
                or labels.get("io.aelev.qualification") == SCOPE
            )
            assert (
                owned or kind == "volumes" and identity in owned_volumes
            ), "FOREIGN_RESOURCE_PRESERVED"
            if kind == "containers":
                owned_volumes.update(
                    m["Name"]
                    for m in row.get("Mounts", [])
                    if m.get("Type") == "volume"
                )
            removals.append((remove, identity))
    for remove, identity in removals:
        docker(*remove, identity)
    return inventory() == BEFORE


def cli() -> int:
    global DRP, INFRA, OUT, IMAGES, ENGINE, PG_IMAGE, DOCKER_CONFIG, SCOPE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--infrastructure-source", type=Path, required=True)
    parser.add_argument("--client-images", type=Path, required=True)
    parser.add_argument("--postgresql-image", required=True)
    parser.add_argument("--expected-engine-id", required=True)
    parser.add_argument("--docker-config", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    assert (
        os.getuid() == 0 and platform.python_version() == "3.13.7"
    ), "PINNED_ROOT_OPERATOR_REQUIRED"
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
        isinstance(v, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", v)
        for v in [args.postgresql_image, *images.values()]
    ), "IMMUTABLE_LOCAL_IMAGE_IDS_REQUIRED"
    ENGINE, PG_IMAGE, DOCKER_CONFIG = (
        args.expected_engine_id,
        args.postgresql_image,
        str(args.docker_config.resolve()),
    )
    SCOPE = "drp-sql-workflow-" + secrets.token_hex(4)
    OUT.mkdir(mode=0o700)
    report: dict[str, Any] = {
        "status": "FAIL",
        "scope": SCOPE,
        "platform_preflight_exercised": False,
        "source_release_admission_exercised": False,
        "queue_resume_issued": False,
        "inference_requested": False,
    }
    started = time.monotonic()
    try:
        report = main()
    except BaseException as error:
        save(
            OUT / "failure.private.json",
            {"type": type(error).__name__, "reason": str(error)},
        )
        report.update(status="FAIL", error_code="QUALIFICATION_FAILED")
    finally:
        try:
            report["baseline_preserved"] = cleanup()
            assert report["baseline_preserved"], "ENGINE_BASELINE_CHANGED"
        except BaseException as error:
            save(
                OUT / "cleanup-failure.private.json",
                {"type": type(error).__name__, "reason": str(error)},
            )
            report.update(
                status="FAIL",
                baseline_preserved=False,
                cleanup_error="CLEANUP_NOT_CONFIRMED",
            )
        report["seconds"] = round(time.monotonic() - started, 3)
        save(OUT / "result.json", report)
    print(
        json.dumps(
            {
                "status": report["status"],
                "baseline_preserved": report.get("baseline_preserved"),
                "platform_admission": False,
            }
        ),
        flush=True,
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(cli())
