"""Prepare native owner images through the pinned infrastructure build API."""

from __future__ import annotations

import argparse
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
        set(value)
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
        isinstance(value["builds"], dict)
        and set(value["builds"]) == set(instances)
        and bool(instances),
        "PLATFORM_BUILD_COVERAGE_INCOMPLETE",
    )
    roles = {
        catalog["product"] + "/" + role["id"]: (source, role)
        for source, catalog in context.catalogs.items()
        for role in catalog["roles"]
    }
    steps = []
    for name, options in sorted(value["builds"].items()):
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
        steps.append(
            {
                "id": name,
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
    material = {
        "workflow": value,
        "bindings": bindings,
        "lock_sha256": workflow.digest(context.lock),
        "inventory_sha256": workflow.digest(context.inventory),
    }
    return workflow.Plan(context, value, bindings, {}, steps, workflow.digest(material))
    roles = {
        catalog["product"] + "/" + role["id"]: (source, role)
        for source, catalog in context.catalogs.items()
        for role in catalog["roles"]
    }
    steps = []
    for name, settings in sorted(value["builds"].items()):
        require(
            isinstance(settings, dict)
            and set(settings) == {"context", "build_arguments"}
            and isinstance(settings["build_arguments"], dict),
            "PLATFORM_BUILD_SETTINGS_INVALID",
        )
        instance = instances[name]
        source, role = roles[instance["role"]]
        require(role.get("opaque") is False, "PLATFORM_BUILD_OPAQUE_FORBIDDEN")
        require(
            source in value["nodes"][instance["node"]]["source_roots"],
            "PLATFORM_BUILD_OWNER_SOURCE_REQUIRED",
        )
        descriptor = instance["build"]
        require(
            isinstance(descriptor, dict)
            and set(descriptor) == {"recipe", "target", "source_sha256"},
            "PLATFORM_BUILD_DESCRIPTOR_INVALID",
        )
        context_name = relative(settings["context"])
        recipe = relative(descriptor["recipe"])
        files = context.manifests[source]["files"]
        require(
            PurePosixPath(context_name).is_relative_to(PurePosixPath(role["owner"]))
            and PurePosixPath(recipe).is_relative_to(PurePosixPath(context_name))
            and recipe in files
            and descriptor["source_sha256"] == "sha256:" + files[recipe]["sha256"],
            "PLATFORM_BUILD_SOURCE_BINDING_INVALID",
        )
        require(
            isinstance(descriptor["target"], str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", descriptor["target"])
            is not None,
            "PLATFORM_BUILD_TARGET_INVALID",
        )
        # Owner API also checks the exact Dockerfile ARG declarations before
        # any Docker effect. Reject secret-like values already on controller.
        arguments = settings["build_arguments"]
        require(len(arguments) <= 64, "PLATFORM_BUILD_ARGUMENTS_INVALID")
        for key, body in arguments.items():
            require(
                isinstance(key, str)
                and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key) is not None
                and re.search(
                    r"PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY", key, re.IGNORECASE
                )
                is None
                and isinstance(body, str)
                and len(body) <= 4096
                and not any(c in body for c in "\0\r\n")
                and re.search(r"://[^/]*@", body) is None,
                "PLATFORM_BUILD_ARGUMENTS_INVALID",
            )
        platform = nodes[instance["node"]]["platform"]
        require(
            platform in {"linux/amd64", "linux/arm64"},
            "PLATFORM_BUILD_PLATFORM_INVALID",
        )
        steps.append(
            {
                "id": name,
                "node": instance["node"],
                "role": instance["role"],
                "source": source,
                "owner": role["owner"],
                "platform": platform,
                **descriptor,
                **settings,
            }
        )
    material = {
        "plan": value,
        "bindings": bindings,
        "lock_sha256": workflow.digest(context.lock),
        "inventory_sha256": workflow.digest(context.inventory),
    }
    return workflow.Plan(context, value, bindings, {}, steps, workflow.digest(material))


def owner_build(
    plan: workflow.Plan, step: dict[str, Any], evidence: Path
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
        {"action": "execute", "binding": binding, "request": request},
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
        "instance": step["id"],
        "node": step["node"],
        "role": step["role"],
        "operation": operation,
        "node_receipt_sha256": workflow.digest(result),
        "owner_result": projection,
    }


def run_plan(plan: workflow.Plan, state: Path) -> dict[str, Any]:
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
        receipts = []
        for step in plan.steps:
            receipts.append(owner_build(plan, step, attempt))
            workflow.save(attempt / "progress.json", {**identity, "builds": receipts})
        result = {
            "status": "PLATFORM_OWNER_IMAGES_BUILT",
            "plan_sha256": plan.sha256,
            "mode": plan.workflow["mode"],
            "builds": receipts,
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "build"))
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
                        key: row[key]
                        for key in ("id", "node", "role", "recipe", "platform")
                    }
                    for row in plan.steps
                ],
                "ready_to_start": False,
            }
        else:
            require(args.state is not None, "PLATFORM_BUILD_STATE_REQUIRED")
            result = run_plan(plan, cast(Path, args.state))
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
