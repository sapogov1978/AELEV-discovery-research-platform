"""Prepare native owner images through the pinned infrastructure build API."""

from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any, cast
import uuid

import platform_preflight as preflight
import platform_workflow as workflow

require = workflow.require
BuildError = workflow.WorkflowError


def relative(value: Any) -> str:
    require(
        isinstance(value, str)
        and bool(value)
        and "\\" not in value
        and not PurePosixPath(value).is_absolute()
        and ".." not in PurePosixPath(value).parts
        and str(PurePosixPath(value)) == value,
        "PLATFORM_BUILD_CONTEXT_INVALID",
    )
    return cast(str, value)


def compile_plan(context: workflow.Context, path: Path) -> workflow.Plan:
    workflow.private(path)
    value = preflight.read(path)
    require(
        set(value) - {"tool_builds"}
        == {"schema_version", "mode", "deployment_id", "bindings", "nodes", "builds"}
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["mode"] in {"qualification", "deployment"},
        "PLATFORM_BUILD_PLAN_INVALID",
    )
    require(
        str(uuid.UUID(value["deployment_id"])) == value["deployment_id"],
        "PLATFORM_BUILD_DEPLOYMENT_INVALID",
    )
    if value["mode"] == "deployment":
        require(
            all(
                row["admission_status"] == "RELEASE_ADMITTED"
                for row in context.lock["sources"]
            ),
            "PLATFORM_BUILD_SOURCE_ADMISSION_REQUIRED",
        )
    require(
        "tools/owner_build.py" in context.manifests["infrastructure"]["files"],
        "PLATFORM_BUILD_EXECUTOR_RELEASE_REQUIRED",
    )
    bindings = workflow.node_bindings(context, value)
    nodes = {row["id"]: row for row in context.inventory["nodes"]}
    instances = {
        row["id"]: row for row in context.inventory["instances"] if "build" in row
    }
    require(
        isinstance(value["builds"], dict) and set(value["builds"]) == set(instances),
        "PLATFORM_BUILD_COVERAGE_INCOMPLETE",
    )
    roles = {
        catalog["product"] + "/" + role["id"]: (source, role)
        for source, catalog in context.catalogs.items()
        for role in catalog["roles"]
    }
    tools = value.get("tool_builds", {})
    require(
        isinstance(tools, dict) and len(tools) <= 10000 and bool(instances or tools),
        "PLATFORM_BUILD_TOOL_SCOPE_INVALID",
    )
    options_by_id = dict(value["builds"])
    instance_ids = {row["id"] for row in context.inventory["instances"]}
    for name, tool in tools.items():
        require(
            isinstance(name, str)
            and re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}", name) is not None
            and name not in instance_ids,
            "PLATFORM_BUILD_TOOL_ID_INVALID",
        )
        require(
            isinstance(tool, dict)
            and set(tool)
            == {
                "node",
                "role",
                "context",
                "recipe",
                "target",
                "source_sha256",
                "build_arguments",
            }
            and isinstance(tool["node"], str)
            and tool["node"] in nodes
            and isinstance(tool["role"], str)
            and tool["role"] in roles,
            "PLATFORM_BUILD_TOOL_BINDING_INVALID",
        )
        require(
            roles[tool["role"]][1]["kind"] == "operation",
            "PLATFORM_BUILD_TOOL_OPERATION_REQUIRED",
        )
        instances[name] = {
            "node": tool["node"],
            "role": tool["role"],
            "build": {key: tool[key] for key in ("recipe", "target", "source_sha256")},
        }
        options_by_id[name] = {key: tool[key] for key in ("context", "build_arguments")}
    steps = []
    for name, options in sorted(options_by_id.items()):
        instance = instances[name]
        require(
            isinstance(options, dict)
            and set(options) == {"context", "build_arguments"},
            "PLATFORM_BUILD_OPTIONS_INVALID",
        )
        source, role = roles[instance["role"]]
        require(role.get("opaque") is False, "PLATFORM_BUILD_OPAQUE_FORBIDDEN")
        require(
            source in value["nodes"][instance["node"]]["source_roots"],
            "PLATFORM_WORKFLOW_SOURCE_BINDING_REQUIRED",
        )
        build = instance["build"]
        require(
            set(build) == {"recipe", "target", "source_sha256"},
            "PLATFORM_BUILD_DESCRIPTOR_INVALID",
        )
        context_path = relative(options["context"])
        recipe, owner = relative(build["recipe"]), relative(role["owner"])
        files = context.manifests[source]["files"]
        require(
            PurePosixPath(context_path).is_relative_to(PurePosixPath(owner))
            and PurePosixPath(recipe).is_relative_to(PurePosixPath(context_path))
            and recipe in files
            and build["source_sha256"] == "sha256:" + files[recipe]["sha256"]
            and preflight.sha(context.roots[source] / recipe)
            == files[recipe]["sha256"],
            "PLATFORM_BUILD_SOURCE_BINDING_INVALID",
        )
        require(
            isinstance(build["target"], str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", build["target"])
            is not None,
            "PLATFORM_BUILD_TARGET_INVALID",
        )
        arguments = options["build_arguments"]
        require(
            isinstance(arguments, dict) and len(arguments) <= 64,
            "PLATFORM_BUILD_ARGUMENTS_INVALID",
        )
        declared = set(
            re.findall(
                r"^\s*ARG\s+([a-zA-Z_][a-zA-Z0-9_]*)",
                (context.roots[source] / recipe).read_text(),
                re.MULTILINE | re.IGNORECASE,
            )
        )
        for key, body in arguments.items():
            require(
                isinstance(key, str)
                and key in declared
                and re.search(
                    r"(?:PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY)", key, re.IGNORECASE
                )
                is None
                and isinstance(body, str)
                and len(body) <= 4096
                and not any(c in body for c in "\0\r\n")
                and re.search(r"://[^/]*@", body) is None,
                "PLATFORM_BUILD_ARGUMENTS_INVALID",
            )
        require(
            nodes[instance["node"]]["platform"] in {"linux/amd64", "linux/arm64"},
            "PLATFORM_BUILD_PLATFORM_INVALID",
        )
        steps.append(
            {
                "id": name,
                **({"kind": "tool"} if name in tools else {}),
                "node": instance["node"],
                "role": instance["role"],
                "source": source,
                "owner": role["owner"],
                "context": context_path,
                "build_arguments": arguments,
                "platform": nodes[instance["node"]]["platform"],
                **build,
            }
        )
    return workflow.Plan(
        context, value, bindings, {}, steps, fingerprint(context, value, bindings)
    )


def fingerprint(
    context: workflow.Context, value: dict[str, Any], bindings: dict[str, Any]
) -> str:
    material = {
        "workflow": value,
        "bindings": bindings,
        "lock_sha256": workflow.digest(context.lock),
        "inventory_sha256": workflow.digest(context.inventory),
    }
    return workflow.digest(material)


def unchanged(plan: workflow.Plan) -> None:
    require(
        plan.sha256 == fingerprint(plan.context, plan.workflow, plan.bindings),
        "PLATFORM_BUILD_PLAN_INPUT_CHANGED",
    )


def owner_build(
    plan: workflow.Plan,
    step: dict[str, Any],
    evidence: Path,
    *,
    observe_only: bool = False,
) -> dict[str, Any]:
    node = plan.workflow["nodes"][step["node"]]
    inventory_node = next(
        row for row in plan.context.inventory["nodes"] if row["id"] == step["node"]
    )
    binding = plan.bindings[inventory_node["executor"]["reference"]]
    helper = "tools/owner_build.py"
    require(
        preflight.sha(plan.context.roots["infrastructure"] / helper)
        == plan.context.manifests["infrastructure"]["files"][helper]["sha256"],
        "PLATFORM_BUILD_EXECUTOR_CHANGED",
    )
    definition = {
        "schema_version": 1,
        "executor_root": node["source_roots"]["infrastructure"],
        "executor_files": {
            name: row["sha256"]
            for name, row in plan.context.manifests["infrastructure"]["files"].items()
        },
        "owner_root": node["source_roots"][step["source"]],
        "owner_files": {
            name: row["sha256"]
            for name, row in plan.context.manifests[step["source"]]["files"].items()
        },
        "catalog": "deployment-catalog.json",
        "role": step["role"],
        "inputs": {},
        **{
            key: step[key]
            for key in (
                "context",
                "recipe",
                "target",
                "source_sha256",
                "platform",
                "build_arguments",
            )
        },
    }
    package = Path(tempfile.mkdtemp(prefix="build-definition-", dir=evidence))
    workflow.save(package / "definition.json", definition)
    checksum = hashlib.sha256(preflight.canonical(definition) + b"\n").hexdigest()
    archive = evidence / ("build-definition-" + uuid.uuid4().hex + ".zip")
    operation = str(
        uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), "build/" + step["id"])
    )
    scope = "build-" + uuid.UUID(operation).hex
    manifest = workflow.sdk(
        plan,
        {
            "action": "pack",
            "root": str(package),
            "files": ["definition.json"],
            "scope": scope,
            "output": str(archive),
        },
        evidence,
    )["manifest"]
    delivered = workflow.sdk(
        plan,
        {
            "action": "deliver",
            "binding": binding,
            "scope": scope,
            "target": node["artifact_root"],
            "manifest": manifest,
            "archive": str(archive),
        },
        evidence,
    )
    require(
        delivered.get("status") == "ARTIFACT_MATERIALIZED",
        "PLATFORM_BUILD_DEFINITION_NOT_DELIVERED",
    )
    target = str(workflow.absolute(delivered["path"]) / "definition.json")
    request = {
        "schema_version": 1,
        "operation": operation,
        "source_root": definition["executor_root"],
        "source_files": definition["executor_files"],
        "state_root": str(
            workflow.absolute(node["journal_root"])
            / hashlib.sha256(
                (
                    plan.workflow["deployment_id"]
                    + "/"
                    + step["source"]
                    + "/"
                    + step["owner"]
                ).encode()
            ).hexdigest()
        ),
        "procedure": "owner-build",
        "arguments": ["build", "--request", target, "--request-sha256", checksum],
        "inputs": {target: checksum},
        "environment": node["environment"],
        "timeout_seconds": 7000,
    }
    result = workflow.sdk(
        plan,
        {
            "action": "status" if observe_only else "execute",
            "binding": binding,
            "request": request,
        },
        evidence,
        timeout_seconds=7120,
    )
    require(
        result.get("status") == "COMMAND_SUCCEEDED",
        (
            "PLATFORM_BUILD_RECONCILIATION_REQUIRED"
            if result.get("status") in {"RESULT_UNKNOWN", "INTENT"}
            else "PLATFORM_BUILD_OWNER_FAILED"
        ),
    )
    projection = result.get("owner_result")
    require(
        isinstance(projection, dict)
        and projection.get("status") == "OWNER_IMAGE_BUILT"
        and projection.get("platform") == step["platform"]
        and isinstance(projection.get("native_image_id"), str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", projection["native_image_id"])
        is not None,
        "PLATFORM_BUILD_RECEIPT_INVALID",
    )
    return {
        "tool" if step.get("kind") == "tool" else "instance": step["id"],
        "node": step["node"],
        "role": step["role"],
        "operation": operation,
        "node_receipt_sha256": workflow.digest(result),
        "owner_result": projection,
    }


def run_plan(
    plan: workflow.Plan, state: Path, *, observe_only: bool = False
) -> dict[str, Any]:
    unchanged(plan)
    workflow.absolute(str(state))
    require(
        not any(state.is_relative_to(root) for root in plan.context.roots.values()),
        "PLATFORM_BUILD_STATE_OUTSIDE_SOURCES_REQUIRED",
    )
    require(
        not any(item.is_symlink() for item in (state, *state.parents)),
        "PLATFORM_WORKFLOW_LINK_REFUSED",
    )
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    workflow.private(state, directory=True)
    lock_path = state / "controller.lock"
    require(not lock_path.is_symlink(), "PLATFORM_WORKFLOW_LINK_REFUSED")
    if lock_path.exists():
        workflow.private(lock_path)
    with lock_path.open("a+b") as lock:
        lock_path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = {"schema_version": 1, "plan_sha256": plan.sha256}
        identity_path = state / "plan.json"
        if identity_path.exists():
            workflow.private(identity_path)
            require(
                preflight.read(identity_path) == identity,
                "PLATFORM_BUILD_PLAN_CHANGED_NEW_SCOPE_REQUIRED",
            )
        else:
            workflow.save(identity_path, identity)
        attempt = Path(tempfile.mkdtemp(prefix="attempt-", dir=state))
        receipts: list[dict[str, Any]] = []
        tool_receipts: list[dict[str, Any]] = []
        for step in plan.steps:
            receipt = owner_build(plan, step, attempt, observe_only=observe_only)
            (tool_receipts if step.get("kind") == "tool" else receipts).append(receipt)
            workflow.save(
                attempt / "progress.json",
                {
                    **identity,
                    "builds": receipts,
                    **(
                        {"tool_builds": tool_receipts}
                        if "tool_builds" in plan.workflow
                        else {}
                    ),
                },
            )
        result = {
            "status": (
                "PLATFORM_OWNER_IMAGES_OBSERVED"
                if observe_only
                else "PLATFORM_OWNER_IMAGES_BUILT"
            ),
            "plan_sha256": plan.sha256,
            "mode": plan.workflow["mode"],
            "builds": receipts,
            **(
                {"tool_builds": tool_receipts} if "tool_builds" in plan.workflow else {}
            ),
            "ready_to_start": False,
            "image_admission_verified": False,
            "owner_readiness_verified": False,
            "full_platform_e2e_verified": False,
            "physical_distribution_verified": False,
            "queue_resume_issued": False,
            "inference_requested_by_controller": False,
        }
        workflow.save(attempt / "result.json", result)
        return result


def context_snapshot(context: workflow.Context) -> dict[str, Any]:
    return copy.deepcopy(
        {
            "lock": context.lock,
            "inventory": context.inventory,
            "roots": {name: str(root) for name, root in context.roots.items()},
            "manifests": context.manifests,
            "catalogs": context.catalogs,
            "build_preparation": context.build_preparation,
        }
    )


def build_identity(context: workflow.Context) -> dict[str, Any]:
    value = context_snapshot(context)
    inventory = value["inventory"]
    inventory.pop("connections", None)
    for node in inventory["nodes"]:
        node.pop("identity", None)
    inventory["nodes"].sort(key=lambda node: node["id"])
    for instance in inventory["instances"]:
        for field in (
            "configuration_ref",
            "configuration_sha256",
            "credentials",
            "state",
            "endpoints",
            "desired",
        ):
            instance.pop(field, None)
    inventory["instances"].sort(key=lambda instance: instance["id"])
    return value


def bind_results(
    plan: workflow.Plan,
    result_path: Path,
    state: Path,
    *,
    startup_context: workflow.Context | None = None,
) -> workflow.Context:
    """Bind native outputs after reconciliation with the target journals."""
    unchanged(plan)
    startup_snapshot = (
        copy.deepcopy(startup_context) if startup_context is not None else plan.context
    )
    startup_fingerprint = workflow.digest(context_snapshot(startup_snapshot))
    if startup_context is not None:
        require(
            build_identity(plan.context) == build_identity(startup_snapshot),
            "PLATFORM_BUILD_STARTUP_BINDING_CHANGED",
        )
    workflow.private(result_path)
    body = result_path.read_bytes()
    expected = preflight.read(result_path)
    require(body == result_path.read_bytes(), "PLATFORM_BUILD_RESULT_CHANGED")
    require(
        expected.get("status") == "PLATFORM_OWNER_IMAGES_BUILT"
        and expected.get("plan_sha256") == plan.sha256
        and expected.get("mode") == plan.workflow["mode"]
        and isinstance(expected.get("builds"), list),
        "PLATFORM_BUILD_RESULT_INVALID",
    )
    required = {step["id"]: step for step in plan.steps}
    supplied: dict[str, dict[str, Any]] = {}
    require(
        ("tool_builds" in expected) == ("tool_builds" in plan.workflow)
        and isinstance(expected.get("tool_builds", []), list),
        "PLATFORM_BUILD_TOOL_RESULT_INVALID",
    )
    rows = [
        (label, row)
        for label, group in (
            ("instance", expected["builds"]),
            ("tool", expected.get("tool_builds", [])),
        )
        for row in group
    ]
    for label, row in rows:
        require(
            isinstance(row, dict)
            and isinstance(row.get(label), str)
            and row[label] in required
            and row[label] not in supplied
            and ("tool" if required[row[label]].get("kind") == "tool" else "instance")
            == label,
            "PLATFORM_BUILD_RESULT_COVERAGE_INVALID",
        )
        step = required[row[label]]
        require(
            row.get("node") == step["node"] and row.get("role") == step["role"],
            "PLATFORM_BUILD_RESULT_BINDING_INVALID",
        )
        supplied[row[label]] = row
    require(set(supplied) == set(required), "PLATFORM_BUILD_RESULT_COVERAGE_INVALID")
    observed = run_plan(plan, state, observe_only=True)
    for actual in [*observed["builds"], *observed.get("tool_builds", [])]:
        name = actual.get("instance", actual.get("tool"))
        require(
            supplied[name] == actual,
            "PLATFORM_BUILD_RESULT_DIFFERS_FROM_TARGET_JOURNAL",
        )
    unchanged(plan)
    if startup_context is not None:
        require(
            workflow.digest(context_snapshot(startup_context)) == startup_fingerprint,
            "PLATFORM_BUILD_STARTUP_CONTEXT_CHANGED",
        )
    inventory = copy.deepcopy(startup_snapshot.inventory)
    for row in inventory["instances"]:
        if row["id"] in supplied:
            row.pop("build")
            row["image"] = supplied[row["id"]]["owner_result"]["native_image_id"]
    preflight.check_image_bindings(startup_snapshot.lock, inventory)
    preparation = {
        "build_plan_sha256": plan.sha256,
        "result_sha256": hashlib.sha256(body).hexdigest(),
        "bindings": plan.bindings,
        "node_environments": {
            name: node["environment"] for name, node in plan.workflow["nodes"].items()
        },
        "image_admission_verified": False,
    }
    if "tool_builds" in plan.workflow:
        preparation["tool_images"] = {
            name: {
                **{
                    key: step[key]
                    for key in (
                        "node",
                        "role",
                        "source",
                        "owner",
                        "recipe",
                        "target",
                        "platform",
                        "source_sha256",
                    )
                },
                "native_image_id": supplied[name]["owner_result"]["native_image_id"],
                "node_receipt_sha256": supplied[name]["node_receipt_sha256"],
            }
            for name, step in required.items()
            if step.get("kind") == "tool"
        }
    if startup_context is not None:
        preparation.update(
            original_build_inventory_sha256=workflow.digest(plan.context.inventory),
            startup_inventory_sha256=workflow.digest(startup_snapshot.inventory),
        )
    return workflow.Context(
        lock=startup_snapshot.lock,
        inventory=inventory,
        roots=startup_snapshot.roots,
        manifests=startup_snapshot.manifests,
        catalogs=startup_snapshot.catalogs,
        build_preparation=preparation,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "build", "status"))
    parser.add_argument(
        "--lock", type=Path, default=preflight.ROOT / "dependencies/platform.lock.json"
    )
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--cosign", type=Path, required=True)
    parser.add_argument("--build-plan", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    try:
        require(sys.version_info[:2] == (3, 13), "PLATFORM_BUILD_PYTHON_313_REQUIRED")
        context = workflow.load_context(
            args.lock, args.sources, args.inventory, args.cosign
        )
        plan = compile_plan(context, args.build_plan)
        if args.action == "plan":
            result = {
                "status": "PLATFORM_OWNER_BUILDS_VALIDATED",
                "plan_sha256": plan.sha256,
                "builds": [
                    {
                        **{
                            key: row[key]
                            for key in ("id", "node", "role", "recipe", "platform")
                        },
                        **({"kind": "tool"} if row.get("kind") == "tool" else {}),
                    }
                    for row in plan.steps
                ],
                "ready_to_start": False,
            }
        else:
            require(args.state is not None, "PLATFORM_BUILD_STATE_REQUIRED")
            result = run_plan(
                plan, cast(Path, args.state), observe_only=args.action == "status"
            )
    except (BuildError, preflight.PreflightError) as error:
        print(json.dumps({"status": "BLOCKED", "code": str(error)}))
        return 2
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "code": "PLATFORM_BUILD_INPUT_OR_ENVIRONMENT_INVALID",
                }
            )
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
