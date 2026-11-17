"""Real-Docker component qualification with synthetic owners, not platform E2E.

Run in an operator environment with Python 3.13, Docker CLI/Compose and an
already present immutable Python image. No production admission is fabricated.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any
import uuid

import platform_workflow as workflow


def command(arguments: list[str]) -> str:
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError("WORKFLOW_QUALIFICATION_DOCKER_COMMAND_FAILED")
    return result.stdout


def baseline() -> dict[str, list[str]]:
    ids = command(["docker", "ps", "--all", "--quiet", "--no-trunc"]).split()
    if not ids:
        return {}
    inspected = subprocess.run(
        ["docker", "inspect", *ids], capture_output=True, text=True, timeout=120
    )
    # Docker may remove an unrelated AutoRemove task between list and inspect.
    # Preserve all returned persistent containers, without hiding daemon errors.
    if inspected.returncode:
        assert inspected.returncode == 1 and all(
            "No such object:" in line for line in inspected.stderr.splitlines() if line
        )
    rows = json.loads(inspected.stdout)
    return {
        row["Id"]: [
            row["State"]["StartedAt"],
            str(row["RestartCount"]),
            row["State"]["Status"],
        ]
        for row in rows
        if not row["HostConfig"].get("AutoRemove")
    }


def manifest(root: Path) -> dict[str, Any]:
    return {
        "files": {
            path.relative_to(root).as_posix(): {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
            }
            for path in root.rglob("*")
            if path.is_file()
        }
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infrastructure-source", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--with-gates", action="store_true")
    parser.add_argument("--with-await", action="store_true")
    args = parser.parse_args()
    args.with_gates = args.with_gates or args.with_await
    assert re.fullmatch(
        r"(?:sha256:[a-f0-9]{64}|[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64})",
        args.image,
    )
    os.umask(0o077)
    output = args.output.resolve()
    assert not output.is_relative_to(Path(__file__).resolve().parents[1])
    assert not output.is_relative_to(args.infrastructure_source.resolve())
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="prepared-workflow-", dir=output))
    scope = "aelev-workflow-" + uuid.uuid4().hex[:12]
    projects = [scope + "-good", scope + "-failure"]
    original = baseline()
    record: dict[str, Any] = {
        "status": "FAIL",
        "scope": "Synthetic prepared DAG through real pinned local SDK and Docker",
        "platform_preflight_exercised": False,
        "source_release_admission_exercised": False,
        "full_platform_e2e_verified": False,
        "owner_readiness_verified": False,
        "physical_distribution_verified": False,
        "inference_requested": False,
        "queue_resume_issued": False,
    }
    image = json.loads(command(["docker", "image", "inspect", args.image]))[0]
    record.update(image=image["Id"], architecture=image["Architecture"])
    executor = root / "executor-source"
    (executor / "tools").mkdir(parents=True)
    helpers = ("node_artifact.py", "node_execution.py", "owner_compose.py")
    for name in helpers:
        shutil.copyfile(
            args.infrastructure_source / "tools" / name, executor / "tools" / name
        )
    owner = root / "owner-source"
    owner.mkdir()
    # A real source file set makes the definition larger than the former 64 KiB
    # private-input cap; none of these files contains a key or domain payload.
    metadata = owner / "metadata"
    metadata.mkdir()
    for index in range(4000):
        (metadata / f"fixture-{index:04}.txt").write_text("qualification\n")
    task = r"import os;f=open('/data/history','ab');f.write(b'migration\n');f.flush();os.fsync(f.fileno());f.close()"
    worker = "import os,time\nwith open('/data/history','ab') as f:\n f.write(b'worker-start\\n');f.flush();os.fsync(f.fileno())\ntime.sleep(600)"
    if args.with_gates:
        worker = worker.replace(
            "time.sleep(600)",
            "time.sleep(3)\nopen('/data/worker-ready','w').close()\ntime.sleep(600)",
        )
    expected_history = b"migration\nworker-start\n" + (
        b"after-ready\n" if args.with_gates else b""
    )

    def history_matches(body: bytes) -> bool:
        if not args.with_await:
            return body == expected_history
        rows = body.splitlines()
        return (
            len(rows) == 4
            and rows[0] == b"migration"
            and sorted(rows[1:3]) == [b"peer-start", b"worker-start"]
            and rows[3] == b"after-ready"
        )

    model = {
        "services": {
            name: {
                "image": image["Id"],
                "restart": "no",
                "network_mode": "none",
                "command": ["python", "-c", code],
                "volumes": ["state:/data"],
                "labels": {"aelev.qualification": scope},
            }
            for name, code in (
                ("worker", worker),
                ("migration", task),
                ("failed-migration", task + ";raise SystemExit(7)"),
            )
        },
        "volumes": {
            "state": {
                "name": "${OWNER_VOLUME}",
                "labels": {"aelev.qualification": scope},
            }
        },
    }
    if args.with_gates:
        model["services"]["worker"]["healthcheck"] = {
            "test": [
                "CMD",
                "python",
                "-c",
                "from pathlib import Path;raise SystemExit(0 if Path('/data/worker-ready').is_file() else 1)",
            ],
            "interval": "1s",
            "timeout": "1s",
            "retries": 10,
        }
        model["services"]["after-readiness"] = {
            **model["services"]["migration"],
            "command": [
                "python",
                "-c",
                "from pathlib import Path;assert Path('/data/worker-ready').is_file();"
                + task.replace("migration", "after-ready"),
            ],
        }
    if args.with_await:
        # Synthetic rendezvous tests scheduling, not a production shared disk.
        # The controller never reads these markers: only Docker native health.
        peer = (
            task.replace("migration", "peer-start")
            + ";import time;time.sleep(3);open('/data/peer-ready','w').close();time.sleep(600)"
        )
        model["services"]["worker-peer"] = {
            **model["services"]["worker"],
            "command": ["python", "-c", peer],
        }
        for name in ("worker", "worker-peer"):
            model["services"][name]["healthcheck"] = {
                **model["services"][name]["healthcheck"],
                "test": [
                    "CMD",
                    "python",
                    "-c",
                    "from pathlib import Path;raise SystemExit(0 if all(Path('/data/'+name+'-ready').is_file() for name in ('worker','peer')) else 1)",
                ],
            }
    (owner / "compose.json").write_text(json.dumps(model))
    catalog = {
        "schema_version": 1,
        "product": "qualification",
        "roles": [
            {
                "id": name,
                "owner": ".",
                "kind": "runtime" if name in {"worker", "worker-peer"} else "operation",
                "recipes": ["compose.json"],
                "opaque": False,
            }
            for name in model["services"]
        ],
    }
    (owner / "deployment-catalog.json").write_text(json.dumps(catalog))
    manifests = {
        "infrastructure": manifest(executor),
        "research-platform": manifest(owner),
    }
    record["sdk_sha256"] = {
        name: manifests["infrastructure"]["files"]["tools/" + name]["sha256"]
        for name in helpers
    }
    record["controller_sha256"] = hashlib.sha256(
        Path(workflow.__file__).read_bytes()
    ).hexdigest()
    record["qualification_sha256"] = hashlib.sha256(
        Path(__file__).read_bytes()
    ).hexdigest()
    binding = root / "binding.json"
    workflow.save(binding, {"kind": "local"})

    def prepare(project: str, *, fail: bool) -> workflow.Plan:
        workspace = root / project
        workspace.mkdir(mode=0o700)
        env = workspace / "owner.env"
        env.write_text("OWNER_VOLUME=" + project + "-state\n")
        env.chmod(0o600)
        template = root / (project + "-template.json")
        workflow.save(
            template,
            {
                "recipes": ["compose.json"],
                "project_directory": str(workspace),
                "project": project,
                "env_file": str(env),
                "inputs": {str(env): hashlib.sha256(env.read_bytes()).hexdigest()},
                "configuration_sha256": None,
            },
        )
        template_sha = "sha256:" + hashlib.sha256(template.read_bytes()).hexdigest()
        context = workflow.Context(
            lock={"sources": [{"admission_status": "SOURCE_RELEASE_CANDIDATE"}]},
            inventory={
                "mode": "local",
                "nodes": [
                    {
                        "id": "local",
                        "executor": {"kind": "local", "reference": "operator:local"},
                    }
                ],
                "instances": [
                    {
                        "id": "worker",
                        "node": "local",
                        "role": "qualification/worker",
                        "image": image["Id"],
                        "configuration_ref": "config:owner",
                        "configuration_sha256": template_sha,
                    }
                ],
            },
            roots={"infrastructure": executor, "research-platform": owner},
            manifests=manifests,
            catalogs={
                "infrastructure": {"product": "infrastructure", "roles": []},
                "research-platform": catalog,
            },
        )
        specification = root / (project + "-workflow.json")
        specification_value: dict[str, Any] = {
            "schema_version": 1,
            "mode": "qualification",
            "deployment_id": str(uuid.uuid4()),
            "bindings": {"operator:local": str(binding)},
            "nodes": {
                "local": {
                    "source_roots": {
                        "infrastructure": str(executor),
                        "research-platform": str(owner),
                    },
                    "artifact_root": str(root / "artifacts"),
                    "journal_root": str(root / "node-journals"),
                    "environment": {},
                }
            },
            "configurations": {"config:owner": str(template)},
            "steps": [
                {
                    "id": "worker",
                    "action": "start",
                    "instance": "worker",
                    "needs": ["migration"],
                },
                {
                    "id": "migration",
                    "action": "task",
                    "node": "local",
                    "role": "qualification/"
                    + ("failed-migration" if fail else "migration"),
                    "image": image["Id"],
                    "configuration_ref": "config:owner",
                    "configuration_sha256": template_sha,
                    "needs": [],
                },
            ],
        }
        if args.with_gates:
            specification_value["gates"] = {
                "worker": {
                    "kind": "docker-health",
                    "timeout_seconds": 120,
                    "interval_seconds": 1,
                }
            }
            if not fail:
                specification_value["steps"].append(
                    {
                        "id": "after-ready",
                        "action": "task",
                        "node": "local",
                        "role": "qualification/after-readiness",
                        "image": image["Id"],
                        "configuration_ref": "config:owner",
                        "configuration_sha256": template_sha,
                        "needs": ["worker"],
                    }
                )
        if args.with_await:
            context.inventory["instances"].append(
                {
                    **context.inventory["instances"][0],
                    "id": "peer",
                    "role": "qualification/worker-peer",
                }
            )
            specification_value["gates"]["peer"] = dict(
                specification_value["gates"]["worker"]
            )
            specification_value["steps"].extend(
                [
                    {
                        "id": "peer",
                        "action": "start",
                        "instance": "peer",
                        "needs": ["migration"],
                    },
                    {
                        "id": "cluster-ready",
                        "action": "await",
                        "instances": ["worker", "peer"],
                        "needs": ["worker", "peer"],
                    },
                ]
            )
            for step in specification_value["steps"]:
                if step["id"] == "after-ready":
                    step["needs"] = ["cluster-ready"]
        workflow.save(specification, specification_value)
        return workflow.compile_plan(context, specification)

    def history(identifier: str) -> bytes:
        target = root / ("history-" + uuid.uuid4().hex)
        command(["docker", "cp", identifier + ":/data/history", str(target)])
        return target.read_bytes()

    try:
        plan = prepare(projects[0], fail=False)
        state = root / "controller-good"
        first = workflow.run_plan(plan, state)
        started_containers = {
            row["owner_result"]["container_id"]
            for row in first["steps"]
            if row["action"] == "start"
        }
        started_at = {
            identity: json.loads(command(["docker", "inspect", identity]))[0]["State"][
                "StartedAt"
            ]
            for identity in started_containers
        }
        worker_result = next(row for row in first["steps"] if row["id"] == "worker")
        identifier = worker_result["owner_result"]["container_id"]
        for _ in range(30):
            if history_matches(history(identifier)):
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("WORKFLOW_QUALIFICATION_WORKER_EFFECT_MISSING")
        before = json.loads(command(["docker", "inspect", identifier]))[0]
        repeated = workflow.run_plan(plan, state)
        assert {
            row["owner_result"]["container_id"]
            for row in repeated["steps"]
            if row["action"] == "start"
        } == started_containers
        assert all(
            json.loads(command(["docker", "inspect", identity]))[0]["State"][
                "StartedAt"
            ]
            == timestamp
            for identity, timestamp in started_at.items()
        )
        assert (
            next(row for row in repeated["steps"] if row["id"] == "worker")[
                "owner_result"
            ]["container_id"]
            == identifier
        )
        assert history_matches(history(identifier))
        after = json.loads(command(["docker", "inspect", identifier]))[0]
        assert before["State"]["StartedAt"] == after["State"]["StartedAt"]
        observed = workflow.run_plan(plan, state, observe_only=True)
        assert [row["action"] for row in observed["steps"]] == (
            ["start", "start", "await"] if args.with_await else ["start"]
        )
        assert history_matches(history(identifier))
        if args.with_gates:
            ready = (
                next(row for row in first["steps"] if row["action"] == "await")[
                    "members"
                ][0]
                if args.with_await
                else worker_result
            )
            assert ready["owner_result"]["health"] == "healthy"
            assert all(
                value["declared_runtime_gates_verified"]
                for value in (first, repeated, observed)
            )
            record.update(
                declared_runtime_gates_verified=True,
                dependent_task_observed_ready_marker=True,
            )
        if args.with_await:
            starts = [row for row in first["steps"] if row["action"] == "start"]
            barrier = next(row for row in first["steps"] if row["action"] == "await")
            assert len(starts) == len(barrier["members"]) == 2
            assert all(
                first["steps"].index(row) < first["steps"].index(barrier)
                for row in starts
            )
            assert all(
                member["owner_result"]["health"] == "healthy"
                for member in barrier["members"]
            )
            record.update(
                peer_starts_before_readiness_barrier=True,
                rendezvous_health_requires_both_peers=True,
                synthetic_shared_owner_volume=True,
                distributed_filesystem_contract_exercised=False,
            )
        record.update(
            successful_task_then_worker=True,
            repeated_effect_count_unchanged=True,
            observation_did_not_execute_task=True,
        )
        definitions = list((root / "artifacts").rglob("definition.json"))
        record["largest_definition_bytes"] = max(
            path.stat().st_size for path in definitions
        )
        assert 65536 < record["largest_definition_bytes"] <= 1024**2
        failed = prepare(projects[1], fail=True)
        for _ in range(2):
            try:
                workflow.run_plan(failed, root / "controller-failed")
            except workflow.WorkflowError as error:
                assert str(error) == "PLATFORM_WORKFLOW_OWNER_STEP_FAILED"
            else:
                raise RuntimeError("WORKFLOW_QUALIFICATION_FAILURE_NOT_BLOCKED")
        assert not command(
            [
                "docker",
                "ps",
                "--all",
                "--quiet",
                "--filter",
                "label=com.docker.compose.project=" + projects[1],
            ]
        ).strip()
        failure_receipts = []
        for path in (root / "node-journals").rglob("receipt.json"):
            value = json.loads(path.read_text())
            if value.get("status") == "OWNER_COMMAND_FAILED":
                failure_receipts.append(value)
        assert len(failure_receipts) == 1
        assert failure_receipts[0]["owner_result"]["owner_exit_code"] == 7
        failed_history = command(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--label",
                "aelev.qualification=" + scope,
                "--volume",
                projects[1] + "-state:/data:ro",
                image["Id"],
                "python",
                "-c",
                "from pathlib import Path;print(Path('/data/history').read_bytes().hex())",
            ]
        ).strip()
        assert bytes.fromhex(failed_history) == b"migration\n"
        record.update(
            failed_dependency_blocked_worker=True,
            failed_task_replay_did_not_rerun=True,
            exact_owner_exit_code=7,
        )
        record["status"] = "PASS"
    finally:
        for project in projects:
            for kind, listing in (
                ("container", ["docker", "ps", "--all", "--quiet"]),
                ("volume", ["docker", "volume", "ls", "--quiet"]),
            ):
                names = command(
                    [
                        *listing,
                        "--filter",
                        "label=com.docker.compose.project=" + project,
                    ]
                ).split()
                for name in names:
                    row = json.loads(command(["docker", kind, "inspect", name]))[0]
                    labels = (
                        row["Config"]["Labels"]
                        if kind == "container"
                        else row["Labels"]
                    )
                    assert labels.get("aelev.qualification") == scope
                    command(
                        [
                            "docker",
                            kind,
                            "rm",
                            *(["--force"] if kind == "container" else []),
                            name,
                        ]
                    )
        current = baseline()
        assert all(current.get(name) == value for name, value in original.items())
        record.update(
            working_containers_preserved=len(original), owned_resources_removed=True
        )
        workflow.save(root / "verification.json", record)
        print(
            json.dumps(
                {"status": record["status"], "evidence": str(root), "record": record}
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
