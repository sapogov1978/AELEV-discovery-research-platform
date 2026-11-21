"""Execute a prepared inventory through pinned owner procedures and receipts."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fcntl
from graphlib import CycleError, TopologicalSorter
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, cast
import uuid

import platform_preflight as preflight
import platform_readiness as readiness
import platform_bootstrap as bootstrap
import platform_fencing as fencing

SOURCE_PRODUCTS = {
    "platform-infrastructure": "infrastructure",
    "discovery-research-platform": "research-platform",
}
TEMPLATE_FIELDS = {
    "recipes",
    "project_directory",
    "project",
    "env_file",
    "inputs",
    "configuration_sha256",
}
SPIRE_RUNTIME_ROLES = {
    "platform-infrastructure/spire-" + component
    for component in ("server", "observer", "status-publisher", "telemetry-sender")
}
SDK = """import json,sys,traceback
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from tools import node_artifact as artifact,node_execution as execution
value=json.load(sys.stdin)
try:
 if value['action']=='pack':
  result={'manifest':artifact.pack_inputs(Path(value['root']),value['files'],value['scope'],Path(value['output']))}
 elif value['action'] in ('deliver','deliver-source'):
  request=artifact.prepare_request('source' if value['action']=='deliver-source' else 'owner-input',value['scope'],value['target'],value['manifest'],Path(value['archive']))
  result=artifact.deliver(value['binding'],request,Path(value['archive']))
 elif value['action'] in ('execute','status'):
  result=execution.invoke(value['binding'],value['request'],value['action'])
 else: raise ValueError('unsupported SDK action')
except (artifact.DeliveryError,execution.ExecutionError) as error:
 print(json.dumps({'status':'BLOCKED','code':str(error)}));sys.exit(2)
except Exception:
 traceback.print_exc()
 print(json.dumps({'status':'BLOCKED','code':'PLATFORM_SDK_CALL_UNVERIFIED'}));sys.exit(2)
print(json.dumps(result))
"""


class WorkflowError(ValueError):
    pass


def require(value: bool, code: str) -> None:
    if not value:
        raise WorkflowError(code)


def gate_configuration(plan: Plan, identity: str) -> dict[str, Any]:
    instance = next(
        row for row in plan.context.inventory["instances"] if row["id"] == identity
    )
    try:
        return readiness.validate(
            plan.workflow["gates"][identity], instance, plan.context.inventory["mode"]
        )
    except readiness.ReadinessError as error:
        raise WorkflowError(str(error)) from error
    except (OSError, ValueError, KeyError, TypeError):
        raise WorkflowError("PLATFORM_WORKFLOW_GATE_INPUT_INVALID") from None


def digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(preflight.canonical(value)).hexdigest()


def absolute(value: Any) -> Path:
    require(isinstance(value, str), "PLATFORM_WORKFLOW_PATH_INVALID")
    path = Path(value)
    require(
        path.is_absolute() and ".." not in path.parts, "PLATFORM_WORKFLOW_PATH_INVALID"
    )
    return path


def private(path: Path, *, directory: bool = False) -> None:
    require(
        not any(item.is_symlink() for item in (path, *path.parents)),
        "PLATFORM_WORKFLOW_LINK_REFUSED",
    )
    info = path.stat()
    require(
        (path.is_dir() if directory else path.is_file())
        and info.st_uid == os.getuid()
        and info.st_mode & 0o077 == 0,
        "PLATFORM_WORKFLOW_PRIVATE_PERMISSIONS_REQUIRED",
    )


def private_source_files(selected: dict[str, Any]) -> dict[str, dict[str, Any]]:
    files = selected.get("private_files", {})
    require(
        isinstance(files, dict) and len(files) <= 127,
        "PLATFORM_WORKFLOW_PRIVATE_FILES_INVALID",
    )
    names: list[PurePosixPath] = []
    for name, item in files.items():
        require(isinstance(name, str), "PLATFORM_WORKFLOW_PRIVATE_FILE_INVALID")
        target = PurePosixPath(name)
        require(
            name == str(target)
            and not target.is_absolute()
            and ".." not in target.parts
            and len(target.parts) > 1
            and target.parts[0] == "secrets"
            and isinstance(item, dict)
            and set(item) == {"source", "sha256", "mode"}
            and type(item["mode"]) is int
            and item["mode"] in {0o600, 0o640}
            and isinstance(item["sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", item["sha256"]) is not None,
            "PLATFORM_WORKFLOW_PRIVATE_FILE_INVALID",
        )
        require(
            not any(
                target.is_relative_to(other) or other.is_relative_to(target)
                for other in names
            ),
            "PLATFORM_WORKFLOW_PRIVATE_FILE_COLLISION",
        )
        path = absolute(item["source"])
        private(path)
        require(
            0 < path.stat().st_size <= 1024**2
            and preflight.sha(path) == item["sha256"],
            "PLATFORM_WORKFLOW_PRIVATE_INPUT_CHANGED",
        )
        names.append(target)
    return cast(dict[str, dict[str, Any]], files)


def save(path: Path, value: dict[str, Any]) -> None:
    require(not path.is_symlink(), "PLATFORM_WORKFLOW_LINK_REFUSED")
    descriptor, pending = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(preflight.canonical(value) + b"\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(pending, path)
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        Path(pending).unlink(missing_ok=True)


@dataclass(frozen=True)
class Context:
    lock: dict[str, Any]
    inventory: dict[str, Any]
    roots: dict[str, Path]
    manifests: dict[str, dict[str, Any]]
    catalogs: dict[str, dict[str, Any]]
    build_preparation: dict[str, Any] | None = None


@dataclass(frozen=True)
class Plan:
    context: Context
    workflow: dict[str, Any]
    bindings: dict[str, dict[str, Any]]
    templates: dict[str, dict[str, Any]]
    steps: list[dict[str, Any]]
    sha256: str


def load_context(lock: Path, sources: Path, inventory: Path, cosign: Path) -> Context:
    result = preflight.preflight(lock, sources, inventory, cosign)
    pins, placement = preflight.load_lock(lock), preflight.read(inventory)
    require(
        digest(pins) == result["lock_sha256"]
        and digest(placement) == result["inventory_sha256"],
        "PLATFORM_WORKFLOW_INPUT_CHANGED",
    )
    index = preflight.read(sources)
    roots, manifests, catalogs = {}, {}, {}
    for pin in pins["sources"]:
        root, _ = preflight.verify_source(pin, index[pin["id"]])
        roots[pin["id"]] = root
        manifests[pin["id"]] = preflight.read(Path(index[pin["id"]]["manifest"]))
        catalogs[pin["id"]] = preflight.read(root / "deployment-catalog.json")
    require(
        "tools/owner_compose.py" in manifests["infrastructure"]["files"],
        "PLATFORM_WORKFLOW_OWNER_EXECUTOR_RELEASE_REQUIRED",
    )
    return Context(pins, placement, roots, manifests, catalogs)


def node_bindings(
    context: Context, workflow: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Use the same node/source boundaries for preparation and execution."""
    nodes = {row["id"]: row for row in context.inventory["nodes"]}
    require(
        isinstance(workflow["nodes"], dict) and set(workflow["nodes"]) == set(nodes),
        "PLATFORM_WORKFLOW_NODE_SET_INVALID",
    )
    bindings = {}
    references = {row["executor"]["reference"] for row in nodes.values()}
    require(
        isinstance(workflow["bindings"], dict)
        and set(workflow["bindings"]) == references,
        "PLATFORM_WORKFLOW_BINDINGS_INVALID",
    )
    for reference, filename in workflow["bindings"].items():
        path = absolute(filename)
        private(path)
        bindings[reference] = preflight.read(path)
    for name, row in workflow["nodes"].items():
        require(
            set(row)
            == {"source_roots", "artifact_root", "journal_root", "environment"},
            "PLATFORM_WORKFLOW_NODE_INVALID",
        )
        require(
            isinstance(row["source_roots"], dict)
            and "infrastructure" in row["source_roots"]
            and set(row["source_roots"]) <= set(context.roots),
            "PLATFORM_WORKFLOW_SOURCE_BINDING_REQUIRED",
        )
        for value in [
            *row["source_roots"].values(),
            row["artifact_root"],
            row["journal_root"],
        ]:
            absolute(value)
        require(
            not any(
                absolute(row[key]).is_relative_to(absolute(root))
                for key in ("artifact_root", "journal_root")
                for root in row["source_roots"].values()
            ),
            "PLATFORM_WORKFLOW_TECHNICAL_ROOT_INSIDE_SOURCE",
        )
        require(
            isinstance(row["environment"], dict)
            and set(row["environment"]) <= {"DOCKER_HOST", "DOCKER_CONFIG"}
            and all(isinstance(value, str) for value in row["environment"].values()),
            "PLATFORM_WORKFLOW_ENVIRONMENT_INVALID",
        )
        binding = bindings[nodes[name]["executor"]["reference"]]
        require(
            binding.get("kind") == nodes[name]["executor"]["kind"],
            "PLATFORM_WORKFLOW_EXECUTOR_MISMATCH",
        )
    return bindings


def native_images(
    context: Context, step: dict[str, Any], native: dict[str, Any]
) -> dict[str, str]:
    """Resolve operator tool outputs only from this node's reconciled receipts."""
    resolved: dict[str, str] = {}
    for key, target in (
        ("runtime_image", "runtime"),
        ("installer_image", "operator-installer"),
    ):
        selected = native[key]
        if isinstance(selected, dict):
            require(
                set(selected) == {"build_tool"}
                and isinstance(selected["build_tool"], str),
                "PLATFORM_WORKFLOW_NATIVE_TOOL_REFERENCE_INVALID",
            )
            tools = (context.build_preparation or {}).get("tool_images", {})
            require(
                isinstance(tools, dict) and selected["build_tool"] in tools,
                "PLATFORM_WORKFLOW_NATIVE_TOOL_RECEIPT_REQUIRED",
            )
            tool = tools[selected["build_tool"]]
            require(
                isinstance(tool, dict)
                and tool.get("node") == step["node"]
                and tool.get("source") == "infrastructure"
                and tool.get("owner") == "spire"
                and tool.get("role") == "platform-infrastructure/spire-operator"
                and tool.get("target") == target
                and tool.get("platform")
                == next(
                    row["platform"]
                    for row in context.inventory["nodes"]
                    if row["id"] == step["node"]
                ),
                "PLATFORM_WORKFLOW_NATIVE_TOOL_BINDING_INVALID",
            )
            selected = tool.get("native_image_id")
        require(
            isinstance(selected, str)
            and re.fullmatch(
                r"(?:sha256:[a-f0-9]{64}|[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64})",
                selected,
            )
            is not None,
            "PLATFORM_WORKFLOW_NATIVE_IMAGE_INVALID",
        )
        resolved[key] = selected
    return resolved


def compile_plan(context: Context, workflow_path: Path) -> Plan:
    private(workflow_path)
    workflow = preflight.read(workflow_path)
    require(
        set(workflow) - {"preparations", "gates", "bootstraps"}
        == {
            "schema_version",
            "mode",
            "deployment_id",
            "bindings",
            "nodes",
            "configurations",
            "steps",
        }
        and type(workflow["schema_version"]) is int
        and workflow["schema_version"] == 1
        and workflow["mode"] in {"qualification", "deployment"},
        "PLATFORM_WORKFLOW_INVALID",
    )
    require(
        str(uuid.UUID(workflow["deployment_id"])) == workflow["deployment_id"],
        "PLATFORM_WORKFLOW_DEPLOYMENT_INVALID",
    )
    if workflow["mode"] == "deployment":
        require(
            all(
                row["admission_status"] == "RELEASE_ADMITTED"
                for row in context.lock["sources"]
            ),
            "PLATFORM_WORKFLOW_SOURCE_ADMISSION_REQUIRED",
        )
    nodes = {row["id"]: row for row in context.inventory["nodes"]}
    instances = {row["id"]: row for row in context.inventory["instances"]}
    bindings = node_bindings(context, workflow)
    if context.build_preparation is not None:
        require(
            workflow["mode"] == "qualification",
            "PLATFORM_WORKFLOW_BUILD_IMAGE_ADMISSION_REQUIRED",
        )
        require(
            bindings == context.build_preparation["bindings"]
            and {name: row["environment"] for name, row in workflow["nodes"].items()}
            == context.build_preparation["node_environments"],
            "PLATFORM_WORKFLOW_BUILD_EXECUTOR_CHANGED",
        )
    templates, template_hashes = {}, {}
    require(
        isinstance(workflow["configurations"], dict),
        "PLATFORM_WORKFLOW_CONFIGURATIONS_INVALID",
    )
    for reference, filename in workflow["configurations"].items():
        path = absolute(filename)
        private(path)
        templates[reference] = preflight.read(path)
        template_hashes[reference] = "sha256:" + preflight.sha(path)
        value = templates[reference]
        if "native_operation" in value:
            require(
                set(value) == fencing.TEMPLATE_FIELDS,
                "PLATFORM_WORKFLOW_FENCING_TEMPLATE_INVALID",
            )
            continue
        require(
            set(value) - {"native_lifecycle"} == TEMPLATE_FIELDS
            and isinstance(value["recipes"], list)
            and bool(value["recipes"])
            and all(isinstance(item, str) for item in value["recipes"]),
            "PLATFORM_WORKFLOW_TEMPLATE_INVALID",
        )
        absolute(value["project_directory"])
        absolute(value["env_file"])
        require(
            isinstance(value["project"], str)
            and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value["project"]) is not None,
            "PLATFORM_WORKFLOW_PROJECT_INVALID",
        )
        require(
            isinstance(value["inputs"], dict) and value["env_file"] in value["inputs"],
            "PLATFORM_WORKFLOW_INPUTS_INVALID",
        )
        for filename, checksum in value["inputs"].items():
            absolute(filename)
            require(
                isinstance(checksum, str)
                and re.fullmatch(r"[a-f0-9]{64}", checksum) is not None,
                "PLATFORM_WORKFLOW_INPUTS_INVALID",
            )
        require(
            value["configuration_sha256"] is None
            or isinstance(value["configuration_sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", value["configuration_sha256"])
            is not None,
            "PLATFORM_WORKFLOW_CONFIGURATION_HASH_INVALID",
        )
    roles = {
        catalog["product"] + "/" + role["id"]: (source, role)
        for source, catalog in context.catalogs.items()
        for role in catalog["roles"]
    }
    require(
        isinstance(workflow["steps"], list) and 0 < len(workflow["steps"]) <= 10000,
        "PLATFORM_WORKFLOW_STEPS_INVALID",
    )
    by_id, covered = {}, set()
    runtime_slots: set[tuple[str, str, str]] = set()
    bootstrap_nodes: set[str] = set()
    try:
        bootstrap_definitions = bootstrap.definitions(context, workflow, templates)
    except (ValueError, OSError, KeyError, TypeError) as error:
        raise WorkflowError("PLATFORM_WORKFLOW_BOOTSTRAP_DEFINITION_INVALID") from error
    for original in workflow["steps"]:
        require(isinstance(original, dict), "PLATFORM_WORKFLOW_STEP_INVALID")
        step = dict(original)
        require(
            isinstance(step.get("id"), str)
            and re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}", step["id"]) is not None
            and step["id"] not in by_id,
            "PLATFORM_WORKFLOW_STEP_DUPLICATE_OR_INVALID",
        )
        require(
            isinstance(step.get("needs"), list)
            and all(isinstance(name, str) for name in step["needs"])
            and len(step["needs"]) == len(set(step["needs"])),
            "PLATFORM_WORKFLOW_DEPENDENCIES_INVALID",
        )
        if step.get("action") == "bootstrap":
            require(
                set(step) == {"id", "action", "node", "needs"}
                and step["node"] in bootstrap_definitions
                and step["node"] not in bootstrap_nodes,
                "PLATFORM_WORKFLOW_BOOTSTRAP_STEP_INVALID",
            )
            bootstrap_nodes.add(step["node"])
            by_id[step["id"]] = step
            continue
        if step.get("action") == "await":
            require(
                set(step) == {"id", "action", "instances", "needs"}
                and isinstance(step["instances"], list)
                and 0 < len(step["instances"]) <= 10000
                and all(isinstance(name, str) for name in step["instances"])
                and len(step["instances"]) == len(set(step["instances"])),
                "PLATFORM_WORKFLOW_AWAIT_INVALID",
            )
            by_id[step["id"]] = step
            continue
        if step.get("action") == "start":
            require(
                set(step) == {"id", "action", "instance", "needs"}
                and step["instance"] in instances,
                "PLATFORM_WORKFLOW_INSTANCE_INVALID",
            )
            require(
                step["instance"] not in covered, "PLATFORM_WORKFLOW_INSTANCE_DUPLICATE"
            )
            instance = instances[step["instance"]]
            require("image" in instance, "PLATFORM_WORKFLOW_BUILD_RECEIPT_REQUIRED")
            step.update(
                {
                    key: instance[key]
                    for key in (
                        "node",
                        "role",
                        "image",
                        "configuration_ref",
                        "configuration_sha256",
                    )
                }
            )
            covered.add(step["instance"])
        else:
            require(
                step.get("action") == "task"
                and set(step)
                == {
                    "id",
                    "action",
                    "node",
                    "role",
                    "image",
                    "configuration_ref",
                    "configuration_sha256",
                    "needs",
                },
                "PLATFORM_WORKFLOW_ACTION_INVALID",
            )
        require(
            step["node"] in nodes and step["role"] in roles,
            "PLATFORM_WORKFLOW_ROLE_OR_NODE_INVALID",
        )
        source, role = roles[step["role"]]
        require(
            (step["action"] == "task" and role["kind"] == "operation")
            or (step["action"] == "start" and role["kind"] in {"runtime", "node"}),
            "PLATFORM_WORKFLOW_ACTION_KIND_MISMATCH",
        )
        require(
            source in workflow["nodes"][step["node"]]["source_roots"],
            "PLATFORM_WORKFLOW_SOURCE_BINDING_REQUIRED",
        )
        reference = step["configuration_ref"]
        require(
            reference in templates
            and template_hashes[reference] == step["configuration_sha256"],
            "PLATFORM_WORKFLOW_CONFIGURATION_CHANGED",
        )
        require(
            all(
                name in role["recipes"] and name in context.manifests[source]["files"]
                for name in templates[reference]["recipes"]
            ),
            "PLATFORM_WORKFLOW_RECIPE_INVALID",
        )
        if "native_operation" in templates[reference]:
            require(
                source == "infrastructure" and role["owner"] == "postgresql",
                "PLATFORM_WORKFLOW_FENCING_ROLE_INVALID",
            )
            fencing.contract(context, step, templates[reference])
        else:
            require(
                step["role"] != fencing.ROLE,
                "PLATFORM_WORKFLOW_FENCING_NATIVE_TASK_REQUIRED",
            )
        native = templates[reference].get("native_lifecycle")
        if "native_lifecycle" in templates[reference]:
            require(
                step["action"] == "start"
                and source == "infrastructure"
                and role["owner"] == "spire"
                and step["role"] in SPIRE_RUNTIME_ROLES
                and "tools/spire_runtime.py" in context.manifests[source]["files"],
                "PLATFORM_WORKFLOW_NATIVE_ROLE_OR_EXECUTOR_INVALID",
            )
            require(
                isinstance(native, dict)
                and set(native)
                == {
                    "kind",
                    "runtime_image",
                    "installer_image",
                    "input_directory",
                    "server",
                }
                and native.get("kind") == "spire",
                "PLATFORM_WORKFLOW_NATIVE_DEFINITION_INVALID",
            )
            native = cast(dict[str, Any], native)
            require(
                re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", templates[reference]["project"])
                is not None,
                "PLATFORM_WORKFLOW_NATIVE_PROJECT_INVALID",
            )
            native_images(context, step, native)
            initial = absolute(native["input_directory"])
            secret_root = (
                absolute(templates[reference]["project_directory"]) / "secrets"
            )
            require(
                initial.is_relative_to(secret_root) and initial != secret_root,
                "PLATFORM_WORKFLOW_NATIVE_INPUT_DIRECTORY_INVALID",
            )
            server = native["server"]
            require(
                isinstance(server, dict), "PLATFORM_WORKFLOW_NATIVE_OPTIONS_INVALID"
            )
            if step["role"] == "platform-infrastructure/spire-server":
                require(
                    set(server) == {"bind_address", "public_port"}
                    and isinstance(server["bind_address"], str)
                    and type(server["public_port"]) is int
                    and 1 <= server["public_port"] <= 65535,
                    "PLATFORM_WORKFLOW_NATIVE_OPTIONS_INVALID",
                )

                try:
                    ipaddress.ip_address(server["bind_address"])
                except ValueError as error:
                    raise WorkflowError(
                        "PLATFORM_WORKFLOW_NATIVE_OPTIONS_INVALID"
                    ) from error
            else:
                require(not server, "PLATFORM_WORKFLOW_NATIVE_OPTIONS_INVALID")
            require(
                os.environ.get("DRP_SPIRE_DOCKER_SOCKET_APPROVAL")
                == "operator-root-equivalent-v1",
                "PLATFORM_WORKFLOW_NATIVE_SOCKET_APPROVAL_REQUIRED",
            )
        if step["action"] == "start":
            slot = (step["node"], templates[reference]["project"], role["id"])
            require(
                slot not in runtime_slots, "PLATFORM_WORKFLOW_REPLICA_SLOT_CONFLICT"
            )
            runtime_slots.add(slot)
        require(
            isinstance(step["image"], str)
            and re.fullmatch(
                r"(?:sha256:[a-f0-9]{64}|[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64})",
                step["image"],
            )
            is not None,
            "PLATFORM_WORKFLOW_IMMUTABLE_IMAGE_REQUIRED",
        )
        step["source"] = source
        step["owner"] = role["owner"]
        by_id[step["id"]] = step
    runtime = {
        name
        for name, row in instances.items()
        if roles[row["role"]][1]["kind"] in {"runtime", "node"}
    }
    for reference, template in templates.items():
        if "native_operation" in template:
            require(
                sum(row.get("configuration_ref") == reference for row in by_id.values())
                == 1,
                "PLATFORM_WORKFLOW_FENCING_TEMPLATE_USAGE_INVALID",
            )
    require(covered == runtime, "PLATFORM_WORKFLOW_RUNTIME_COVERAGE_INCOMPLETE")
    require(
        bootstrap_nodes == set(bootstrap_definitions),
        "PLATFORM_WORKFLOW_BOOTSTRAP_COVERAGE_INCOMPLETE",
    )
    preparations = workflow.get("preparations", {})
    require(isinstance(preparations, dict), "PLATFORM_WORKFLOW_PREPARATIONS_INVALID")
    if "preparations" in workflow:
        require(
            set(preparations)
            == {
                name for name, row in templates.items() if "native_operation" not in row
            },
            "PLATFORM_WORKFLOW_PREPARATION_COVERAGE_INCOMPLETE",
        )
        require(
            "tools/owner_prepare.py" in context.manifests["infrastructure"]["files"],
            "PLATFORM_WORKFLOW_OWNER_PREPARER_RELEASE_REQUIRED",
        )
    workspaces: list[tuple[str, Path]] = []
    for reference, item in preparations.items():
        require(
            isinstance(item, dict)
            and set(item) - {"private_files"} == {"node", "role", "environment_file"}
            and item["node"] in nodes
            and item["role"] in roles,
            "PLATFORM_WORKFLOW_PREPARATION_INVALID",
        )
        source, role = roles[item["role"]]
        files = private_source_files(item)
        public_names = [
            PurePosixPath(name).relative_to(PurePosixPath(role["owner"]))
            for name in context.manifests[source]["files"]
            if PurePosixPath(name).is_relative_to(PurePosixPath(role["owner"]))
        ]
        require(
            not any(
                PurePosixPath(name).is_relative_to(public)
                or public.is_relative_to(PurePosixPath(name))
                for name in files
                for public in public_names
            ),
            "PLATFORM_WORKFLOW_PRIVATE_FILE_COLLISION",
        )
        require(
            all(
                PurePosixPath(name).is_relative_to(PurePosixPath(role["owner"]))
                for name in role["recipes"]
            ),
            "PLATFORM_WORKFLOW_PREPARATION_RECIPE_OWNER_MISMATCH",
        )
        require(
            source in workflow["nodes"][item["node"]]["source_roots"],
            "PLATFORM_WORKFLOW_SOURCE_BINDING_REQUIRED",
        )
        template = templates[reference]
        workspace = absolute(template["project_directory"])
        require(
            any(step.get("configuration_ref") == reference for step in by_id.values()),
            "PLATFORM_WORKFLOW_PREPARATION_UNUSED_CONFIGURATION",
        )
        require(
            set(template["inputs"]) == {template["env_file"]},
            "PLATFORM_WORKFLOW_PREPARATION_INPUT_SCOPE_INVALID",
        )
        require(
            not any(
                workspace.is_relative_to(absolute(root))
                or absolute(root).is_relative_to(workspace)
                for root in workflow["nodes"][item["node"]]["source_roots"].values()
            ),
            "PLATFORM_WORKFLOW_PREPARATION_SOURCE_OVERLAP",
        )
        require(
            workspace.parent
            == absolute(workflow["nodes"][item["node"]]["artifact_root"]),
            "PLATFORM_WORKFLOW_PREPARATION_PARENT_INVALID",
        )
        require(
            template["env_file"] == str(workspace / ".env"),
            "PLATFORM_WORKFLOW_PREPARATION_ENV_TARGET_INVALID",
        )
        environment_file = absolute(item["environment_file"])
        private(environment_file)
        require(
            0 < environment_file.stat().st_size <= 1024**2,
            "PLATFORM_WORKFLOW_PREPARATION_ENV_INVALID",
        )
        body = environment_file.read_bytes()
        require(b"\0" not in body, "PLATFORM_WORKFLOW_PREPARATION_ENV_INVALID")
        try:
            body.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WorkflowError("PLATFORM_WORKFLOW_PREPARATION_ENV_INVALID") from error
        require(
            hashlib.sha256(body).hexdigest()
            == template["inputs"][template["env_file"]],
            "PLATFORM_WORKFLOW_PREPARATION_ENV_CHANGED",
        )
        for step in by_id.values():
            if step.get("configuration_ref") == reference:
                require(
                    step["node"] == item["node"]
                    and step["source"] == source
                    and step["owner"] == role["owner"],
                    "PLATFORM_WORKFLOW_PREPARATION_OWNER_MISMATCH",
                )
        require(
            not any(
                node == item["node"]
                and (workspace.is_relative_to(other) or other.is_relative_to(workspace))
                for node, other in workspaces
            ),
            "PLATFORM_WORKFLOW_PREPARATION_WORKSPACE_CONFLICT",
        )
        workspaces.append((item["node"], workspace))
    gates = workflow.get("gates", {})
    require(isinstance(gates, dict), "PLATFORM_WORKFLOW_GATES_INVALID")
    if "gates" in workflow:
        require(set(gates) == runtime, "PLATFORM_WORKFLOW_GATE_COVERAGE_INCOMPLETE")
        for identity, gate in gates.items():
            try:
                readiness.validate(gate, instances[identity], context.inventory["mode"])
            except readiness.ReadinessError as error:
                raise WorkflowError(str(error)) from error
            except (OSError, ValueError, KeyError, TypeError):
                raise WorkflowError("PLATFORM_WORKFLOW_GATE_INPUT_INVALID") from None
    require(
        all(name in by_id for step in by_id.values() for name in step["needs"]),
        "PLATFORM_WORKFLOW_DEPENDENCY_MISSING",
    )
    try:
        order = tuple(
            TopologicalSorter(
                {name: row["needs"] for name, row in by_id.items()}
            ).static_order()
        )
    except CycleError as error:
        raise WorkflowError("PLATFORM_WORKFLOW_DEPENDENCY_CYCLE") from error
    if bootstrap_nodes:
        ancestors_by_id: dict[str, set[str]] = {}
        for name in order:
            step = by_id[name]
            ancestors_by_id[name] = set(step["needs"])
            for predecessor in step["needs"]:
                ancestors_by_id[name].update(ancestors_by_id[predecessor])
        starts = {
            step["instance"]: step["id"]
            for step in by_id.values()
            if step["action"] == "start"
        }
        for step in by_id.values():
            if step["action"] != "bootstrap":
                continue
            for registration in bootstrap_definitions[step["node"]]["registrations"]:
                require(
                    starts[registration["server_instance"]]
                    in ancestors_by_id[step["id"]],
                    "PLATFORM_WORKFLOW_BOOTSTRAP_SERVER_DEPENDENCY_REQUIRED",
                )
            for start in by_id.values():
                if (
                    start["action"] == "start"
                    and start["node"] == step["node"]
                    and start["role"] != "platform-infrastructure/spire-server"
                ):
                    require(
                        step["id"] in ancestors_by_id[start["id"]],
                        "PLATFORM_WORKFLOW_BOOTSTRAP_RUNTIME_DEPENDENCY_REQUIRED",
                    )
    awaits = [step for step in by_id.values() if step["action"] == "await"]
    if awaits:
        require("gates" in workflow, "PLATFORM_WORKFLOW_AWAIT_GATES_REQUIRED")
        starts = {
            step["instance"]: step["id"]
            for step in by_id.values()
            if step["action"] == "start"
        }
        ancestors: dict[str, set[str]] = {}
        awaited: set[str] = set()
        for name in order:
            step = by_id[name]
            ancestors[name] = set(step["needs"])
            for predecessor in step["needs"]:
                ancestors[name].update(ancestors[predecessor])
            if step["action"] != "await":
                continue
            members = set(step["instances"])
            require(
                members <= runtime and not members & awaited,
                "PLATFORM_WORKFLOW_AWAIT_COVERAGE_INVALID",
            )
            require(
                all(starts[member] in ancestors[name] for member in members),
                "PLATFORM_WORKFLOW_AWAIT_START_DEPENDENCY_REQUIRED",
            )
            awaited.update(members)
        require(awaited == runtime, "PLATFORM_WORKFLOW_AWAIT_COVERAGE_INCOMPLETE")
    fencing.groups(context, [by_id[name] for name in order], templates)
    return Plan(
        context,
        workflow,
        bindings,
        templates,
        [by_id[name] for name in order],
        fingerprint(context, workflow, bindings, templates),
    )


def fingerprint(
    context: Context,
    workflow: dict[str, Any],
    bindings: dict[str, Any],
    templates: dict[str, Any],
) -> str:
    material = {
        "workflow": workflow,
        "templates": templates,
        "bindings": bindings,
        "lock_sha256": digest(context.lock),
        "inventory_sha256": digest(context.inventory),
    }
    if context.build_preparation is not None:
        material["build_preparation"] = context.build_preparation
    if "gates" in workflow:
        material["probe_helper_sha256"] = preflight.sha(Path(readiness.__file__))
    if "bootstraps" in workflow:
        material["bootstrap_definitions"] = {
            name: preflight.sha(absolute(filename))
            for name, filename in workflow["bootstraps"].items()
        }
        material["bootstrap_helpers"] = {
            name: preflight.sha(Path(__file__).with_name(name))
            for name in ("platform_bootstrap.py", "platform_bootstrap_source.py")
        }
    return digest(material)


def sdk(
    plan: Plan,
    value: dict[str, Any],
    evidence: Path,
    *,
    timeout_seconds: int = 1020,
) -> dict[str, Any]:
    root = plan.context.roots["infrastructure"]
    for name in (
        "tools/node_artifact.py",
        "tools/node_execution.py",
        "tools/owner_compose.py",
    ):
        require(
            preflight.sha(root / name)
            == plan.context.manifests["infrastructure"]["files"][name]["sha256"],
            "PLATFORM_WORKFLOW_SDK_CHANGED",
        )
    attempt = Path(tempfile.mkdtemp(prefix="sdk-", dir=evidence))
    save(attempt / "request.json", value)
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", SDK, str(root)],
            input=preflight.canonical(value),
            capture_output=True,
            env=preflight.environment(),
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorkflowError(
            "PLATFORM_WORKFLOW_SDK_UNKNOWN_RECONCILE_BEFORE_RETRY"
        ) from error
    for name, data in (("stdout", result.stdout), ("stderr", result.stderr)):
        path = attempt / name
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
    require(len(result.stdout) <= 1024**2, "PLATFORM_WORKFLOW_SDK_REPLY_INVALID")
    try:
        reply = json.loads(result.stdout)
    except ValueError as error:
        raise WorkflowError(
            "PLATFORM_WORKFLOW_SDK_UNKNOWN_RECONCILE_BEFORE_RETRY"
        ) from error
    require(isinstance(reply, dict), "PLATFORM_WORKFLOW_SDK_REPLY_INVALID")
    if result.returncode:
        code = reply.get("code", "")
        raise WorkflowError(
            code
            if isinstance(code, str)
            and re.fullmatch(r"(?:NODE|ARTIFACT|OWNER|PLATFORM)_[A-Z_]+", code)
            else "PLATFORM_WORKFLOW_SDK_CALL_BLOCKED"
        )
    return cast(dict[str, Any], reply)


def owner_call(
    plan: Plan,
    step: dict[str, Any],
    action: str,
    configuration: str | None,
    evidence: Path,
    *,
    deadline: float | None = None,
) -> dict[str, Any]:
    if "native_operation" in plan.templates[step["configuration_ref"]]:
        require(deadline is None, "PLATFORM_WORKFLOW_FENCING_GATE_DEADLINE_REFUSED")
        return fencing.call(plan, step, action, configuration, evidence, sdk)
    native = "native_lifecycle" in plan.templates[step["configuration_ref"]]

    def remaining(default: int = 1020) -> int:
        if deadline is None:
            return default
        seconds = int(deadline - time.monotonic())
        require(seconds > 0, "PLATFORM_WORKFLOW_GATE_DEADLINE_EXCEEDED")
        return min(default, seconds)

    def invoke(value: dict[str, Any]) -> dict[str, Any]:
        if deadline is None:
            if native:
                return sdk(plan, value, evidence, timeout_seconds=1920)
            return sdk(plan, value, evidence)
        return sdk(plan, value, evidence, timeout_seconds=remaining())

    node = plan.workflow["nodes"][step["node"]]
    inventory_node = next(
        row for row in plan.context.inventory["nodes"] if row["id"] == step["node"]
    )
    binding = plan.bindings[inventory_node["executor"]["reference"]]
    template = plan.templates[step["configuration_ref"]]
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
        "image": step["image"],
        **template,
        "configuration_sha256": configuration,
    }
    if native and step["configuration_ref"] in plan.workflow.get("preparations", {}):
        prepared = plan.workflow["preparations"][step["configuration_ref"]]
        definition["inputs"] = {
            **definition["inputs"],
            **{
                str(absolute(template["project_directory"]) / relative): row["sha256"]
                for relative, row in private_source_files(prepared).items()
            },
        }
    if native:
        definition["native_lifecycle"] = {
            **template["native_lifecycle"],
            **native_images(plan.context, step, template["native_lifecycle"]),
        }
        definition["expected_runtime"] = None
    observation = action in {"plan", "status"}
    require(
        deadline is None or observation, "PLATFORM_WORKFLOW_GATE_OBSERVATION_REQUIRED"
    )
    operation = (
        str(uuid.uuid4())
        if observation
        else str(
            uuid.uuid5(
                uuid.UUID(plan.workflow["deployment_id"]), step["id"] + "/" + action
            )
        )
    )

    def deliver_definition(body: dict[str, Any]) -> tuple[str, str]:
        package = Path(tempfile.mkdtemp(prefix="definition-", dir=evidence))
        save(package / "definition.json", body)
        archive = evidence / ("definition-" + uuid.uuid4().hex + ".zip")
        scope = (
            "step-"
            + uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), step["id"]).hex
        )
        manifest = invoke(
            {
                "action": "pack",
                "root": str(package),
                "files": ["definition.json"],
                "scope": scope,
                "output": str(archive),
            }
        )["manifest"]
        delivered = invoke(
            {
                "action": "deliver",
                "binding": binding,
                "scope": scope,
                "target": node["artifact_root"],
                "manifest": manifest,
                "archive": str(archive),
            }
        )
        require(
            delivered.get("status") == "ARTIFACT_MATERIALIZED",
            "PLATFORM_WORKFLOW_DEFINITION_NOT_DELIVERED",
        )
        return (
            str(absolute(delivered["path"]) / "definition.json"),
            hashlib.sha256(preflight.canonical(body) + b"\n").hexdigest(),
        )

    definition_path, definition_sha256 = deliver_definition(definition)
    request = {
        "schema_version": 1,
        "operation": operation,
        "source_root": definition["executor_root"],
        "source_files": definition["executor_files"],
        "state_root": str(
            absolute(node["journal_root"])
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
        "procedure": "spire-runtime" if native else "owner-compose",
        "arguments": [
            action,
            "--request",
            definition_path,
            "--request-sha256",
            definition_sha256,
        ],
        "inputs": {
            **definition["inputs"],
            definition_path: definition_sha256,
        },
        "environment": {
            **node["environment"],
            **(
                {"DRP_SPIRE_DOCKER_SOCKET_APPROVAL": "operator-root-equivalent-v1"}
                if native
                else {}
            ),
        },
        "timeout_seconds": remaining(1800 if native else 900),
    }
    if native and action == "status":
        original = {
            **request,
            "operation": str(
                uuid.uuid5(
                    uuid.UUID(plan.workflow["deployment_id"]), step["id"] + "/start"
                )
            ),
            "arguments": ["start", *request["arguments"][1:]],
            "timeout_seconds": 1800,
        }
        receipt = invoke({"action": "status", "binding": binding, "request": original})
        if receipt.get("status") == "NOT_OBSERVED":
            return {
                "status": "OWNER_ROLE_ABSENT",
                "configuration_sha256": configuration,
            }
        initial = receipt.get("owner_result")
        require(
            receipt.get("status") == "COMMAND_SUCCEEDED"
            and isinstance(initial, dict)
            and initial.get("status") == "OWNER_ROLE_RUNNING"
            and initial.get("configuration_sha256") == configuration,
            "PLATFORM_WORKFLOW_NATIVE_START_RECONCILIATION_REQUIRED",
        )
        initial = cast(dict[str, Any], initial)
        for key, pattern in {
            "container_id": r"[a-f0-9]{64}",
            "native_image_id": r"sha256:[a-f0-9]{64}",
            "incarnation_sha256": r"[a-f0-9]{64}",
        }.items():
            require(
                isinstance(initial.get(key), str)
                and re.fullmatch(pattern, initial[key]) is not None,
                "PLATFORM_WORKFLOW_NATIVE_START_RECEIPT_INVALID",
            )
        definition["expected_runtime"] = {
            key: initial[key]
            for key in (
                "configuration_sha256",
                "container_id",
                "native_image_id",
                "incarnation_sha256",
            )
        }
        definition_path, definition_sha256 = deliver_definition(definition)
        request["arguments"] = [
            action,
            "--request",
            definition_path,
            "--request-sha256",
            definition_sha256,
        ]
        request["inputs"] = {**definition["inputs"], definition_path: definition_sha256}
    result = invoke({"action": "execute", "binding": binding, "request": request})
    require(
        result.get("status") == "COMMAND_SUCCEEDED",
        (
            "PLATFORM_WORKFLOW_OWNER_RECONCILIATION_REQUIRED"
            if result.get("status") in {"RESULT_UNKNOWN", "INTENT"}
            else "PLATFORM_WORKFLOW_OWNER_STEP_FAILED"
        ),
    )
    projection = result.get("owner_result")
    require(isinstance(projection, dict), "PLATFORM_WORKFLOW_OWNER_RESULT_REQUIRED")
    return cast(dict[str, Any], projection)


def deliver_files(
    plan: Plan,
    node_name: str,
    scope: str,
    package: Path,
    files: list[str],
    evidence: Path,
) -> dict[str, Any]:
    node = plan.workflow["nodes"][node_name]
    inventory_node = next(
        row for row in plan.context.inventory["nodes"] if row["id"] == node_name
    )
    binding = plan.bindings[inventory_node["executor"]["reference"]]
    archive = evidence / ("inputs-" + uuid.uuid4().hex + ".zip")
    manifest = sdk(
        plan,
        {
            "action": "pack",
            "root": str(package),
            "files": files,
            "scope": scope,
            "output": str(archive),
        },
        evidence,
    )["manifest"]
    delivered = sdk(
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
        "PLATFORM_WORKFLOW_PREPARATION_NOT_DELIVERED",
    )
    return delivered


def configuration_call(
    plan: Plan, reference: str, action: str, evidence: Path
) -> dict[str, Any]:
    selected = plan.workflow["preparations"][reference]
    template = plan.templates[reference]
    node = plan.workflow["nodes"][selected["node"]]
    inventory_node = next(
        row for row in plan.context.inventory["nodes"] if row["id"] == selected["node"]
    )
    binding = plan.bindings[inventory_node["executor"]["reference"]]
    helper = "tools/owner_prepare.py"
    require(
        preflight.sha(plan.context.roots["infrastructure"] / helper)
        == plan.context.manifests["infrastructure"]["files"][helper]["sha256"],
        "PLATFORM_WORKFLOW_PREPARER_CHANGED",
    )
    initial = absolute(selected["environment_file"])
    private(initial)
    body = initial.read_bytes()
    checksum = hashlib.sha256(body).hexdigest()
    require(
        checksum == template["inputs"][template["env_file"]],
        "PLATFORM_WORKFLOW_PREPARATION_ENV_CHANGED",
    )
    package = Path(tempfile.mkdtemp(prefix="owner-environment-", dir=evidence))
    descriptor = os.open(
        package / "initial.env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(body)
    selected_files = private_source_files(selected)
    packaged_files = {}
    for index, (name, item) in enumerate(sorted(selected_files.items())):
        relative = "private-" + str(index)
        body = absolute(item["source"]).read_bytes()
        require(
            hashlib.sha256(body).hexdigest() == item["sha256"],
            "PLATFORM_WORKFLOW_PRIVATE_INPUT_CHANGED",
        )
        descriptor = os.open(
            package / relative, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(body)
        packaged_files[name] = relative
    scope = (
        "workspace-"
        + uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), reference).hex
    )
    environment = deliver_files(
        plan,
        selected["node"],
        scope + "-env",
        package,
        ["initial.env", *packaged_files.values()],
        evidence,
    )
    environment_path = str(absolute(environment["path"]) / "initial.env")
    source = next(
        source
        for source, catalog in plan.context.catalogs.items()
        if any(
            catalog["product"] + "/" + role["id"] == selected["role"]
            for role in catalog["roles"]
        )
    )
    definition = {
        "schema_version": 1,
        "executor_root": node["source_roots"]["infrastructure"],
        "executor_files": {
            name: row["sha256"]
            for name, row in plan.context.manifests["infrastructure"]["files"].items()
        },
        "owner_root": node["source_roots"][source],
        "owner_files": {
            name: row["sha256"]
            for name, row in plan.context.manifests[source]["files"].items()
        },
        "catalog": "deployment-catalog.json",
        "role": selected["role"],
        "workspace": template["project_directory"],
        "env_file": environment_path,
        "inputs": {environment_path: checksum},
    }
    if selected_files:
        definition["private_files"] = {
            name: {
                "source": str(absolute(environment["path"]) / packaged_files[name]),
                "mode": item["mode"],
            }
            for name, item in selected_files.items()
        }
        definition["inputs"].update(
            {
                str(absolute(environment["path"]) / packaged_files[name]): item[
                    "sha256"
                ]
                for name, item in selected_files.items()
            }
        )
    package = Path(tempfile.mkdtemp(prefix="workspace-definition-", dir=evidence))
    save(package / "definition.json", definition)
    definition_checksum = hashlib.sha256(
        preflight.canonical(definition) + b"\n"
    ).hexdigest()
    delivered = deliver_files(
        plan,
        selected["node"],
        scope + "-definition",
        package,
        ["definition.json"],
        evidence,
    )
    filename = str(absolute(delivered["path"]) / "definition.json")
    operation = (
        str(uuid.uuid4())
        if action == "status"
        else str(
            uuid.uuid5(
                uuid.UUID(plan.workflow["deployment_id"]),
                "workspace/" + reference + "/prepare",
            )
        )
    )
    request = {
        "schema_version": 1,
        "operation": operation,
        "source_root": definition["executor_root"],
        "source_files": definition["executor_files"],
        "state_root": str(
            absolute(node["journal_root"])
            / hashlib.sha256(
                (plan.workflow["deployment_id"] + "/workspace/" + reference).encode()
            ).hexdigest()
        ),
        "procedure": "owner-prepare",
        "arguments": [
            action,
            "--request",
            filename,
            "--request-sha256",
            definition_checksum,
        ],
        "inputs": {**definition["inputs"], filename: definition_checksum},
        "environment": node["environment"],
        "timeout_seconds": 600,
    }
    result = sdk(
        plan, {"action": "execute", "binding": binding, "request": request}, evidence
    )
    require(
        result.get("status") == "COMMAND_SUCCEEDED",
        (
            "PLATFORM_WORKFLOW_PREPARATION_RECONCILIATION_REQUIRED"
            if result.get("status") in {"RESULT_UNKNOWN", "INTENT"}
            else "PLATFORM_WORKFLOW_PREPARATION_FAILED"
        ),
    )
    projection = result.get("owner_result")
    require(
        isinstance(projection, dict)
        and projection.get("status") == "OWNER_CONFIGURATION_PREPARED"
        and all(
            isinstance(projection.get(key), str)
            and re.fullmatch(r"[a-f0-9]{64}", projection[key]) is not None
            for key in ("workspace_sha256", "public_files_sha256", "environment_sha256")
        )
        and projection["environment_sha256"] == checksum,
        "PLATFORM_WORKFLOW_PREPARATION_RESULT_UNVERIFIED",
    )
    return cast(dict[str, Any], projection)


def run_gate(
    plan: Plan,
    step: dict[str, Any],
    configuration: str,
    initial: dict[str, Any],
    evidence: Path,
    *,
    observe_only: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    selected = gate_configuration(plan, step["instance"])
    deadline = time.monotonic() + selected["timeout_seconds"]
    current = initial
    observations = 0
    while True:
        require(
            plan.sha256
            == fingerprint(plan.context, plan.workflow, plan.bindings, plan.templates),
            "PLATFORM_WORKFLOW_PLAN_INPUT_CHANGED",
        )
        selected = gate_configuration(plan, step["instance"])
        require(
            current.get("status") == "OWNER_ROLE_RUNNING",
            "PLATFORM_WORKFLOW_GATE_PROCESS_NOT_RUNNING",
        )
        health = current.get("health")
        require(health != "unhealthy", "PLATFORM_WORKFLOW_GATE_PROCESS_UNHEALTHY")
        observations += 1
        verified = False
        if selected["kind"] == "docker-health":
            require(
                health in {"healthy", "starting"},
                "PLATFORM_WORKFLOW_GATE_HEALTHCHECK_REQUIRED",
            )
            verified = health == "healthy"
        else:
            attempt = Path(tempfile.mkdtemp(prefix="http-probe-", dir=evidence))
            save(attempt / "request.json", selected)
            remaining = deadline - time.monotonic()
            require(remaining > 0, "PLATFORM_WORKFLOW_GATE_DEADLINE_EXCEEDED")
            reply: dict[str, Any]
            try:
                result = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", str(Path(readiness.__file__))],
                    input=preflight.canonical(selected),
                    capture_output=True,
                    env=preflight.environment(),
                    timeout=min(remaining, selected["request_timeout_seconds"] + 0.5),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                reply = {
                    "status": "NOT_READY",
                    "code": "PLATFORM_GATE_PROBE_DEADLINE_EXCEEDED",
                }
            else:
                require(
                    result.returncode == 0 and len(result.stdout) <= 65536,
                    "PLATFORM_WORKFLOW_GATE_REPLY_INVALID",
                )
                try:
                    reply = json.loads(result.stdout)
                except ValueError as error:
                    raise WorkflowError(
                        "PLATFORM_WORKFLOW_GATE_REPLY_INVALID"
                    ) from error
                require(
                    isinstance(reply, dict)
                    and set(reply) <= {"status", "code", "response_status"}
                    and reply.get("status") in {"READY", "NOT_READY", "BLOCKED"}
                    and isinstance(reply.get("code"), str)
                    and re.fullmatch(r"PLATFORM_GATE_[A-Z_]{1,80}", reply["code"])
                    is not None
                    and (
                        "response_status" not in reply
                        or (
                            type(reply["response_status"]) is int
                            and 100 <= reply["response_status"] <= 599
                        )
                    ),
                    "PLATFORM_WORKFLOW_GATE_REPLY_INVALID",
                )
            save(attempt / "result.json", reply)
            require(reply["status"] != "BLOCKED", "PLATFORM_WORKFLOW_GATE_FAILED")
            verified = reply["status"] == "READY"
        if verified:
            return (
                {
                    "status": "DECLARED_GATE_PASSED",
                    "kind": selected["kind"],
                    "observations": observations,
                },
                current,
            )
        require(not observe_only, "PLATFORM_WORKFLOW_GATE_NOT_READY")
        remaining = deadline - time.monotonic()
        require(remaining > 0, "PLATFORM_WORKFLOW_GATE_DEADLINE_EXCEEDED")
        time.sleep(min(selected["interval_seconds"], remaining))
        current = owner_call(
            plan, step, "status", configuration, evidence, deadline=deadline
        )


def plan_owner_step(plan: Plan, step: dict[str, Any], evidence: Path) -> str:
    """Freshly bind the owner workspace/configuration before commands or probes."""
    if step["configuration_ref"] in plan.workflow.get("preparations", {}):
        configuration_call(plan, step["configuration_ref"], "status", evidence)
    planned = owner_call(plan, step, "plan", None, evidence)
    require(
        planned.get("status")
        == (
            "OWNER_NATIVE_PLANNED"
            if {"native_lifecycle", "native_operation"}
            & plan.templates[step["configuration_ref"]].keys()
            else "OWNER_COMPOSE_PLANNED"
        ),
        "PLATFORM_WORKFLOW_OWNER_PLAN_FAILED",
    )
    configuration = planned.get("configuration_sha256")
    require(
        isinstance(configuration, str)
        and re.fullmatch(r"[a-f0-9]{64}", configuration) is not None,
        "PLATFORM_WORKFLOW_OWNER_CONFIGURATION_UNVERIFIED",
    )
    expected = plan.templates[step["configuration_ref"]]["configuration_sha256"]
    require(
        expected is None or expected == configuration,
        "PLATFORM_WORKFLOW_OWNER_CONFIGURATION_CHANGED",
    )
    return cast(str, configuration)


def run_await(
    plan: Plan, step: dict[str, Any], evidence: Path, *, observe_only: bool
) -> dict[str, Any]:
    starts = {row["instance"]: row for row in plan.steps if row["action"] == "start"}
    members = []
    for identity in step["instances"]:
        member = starts[identity]
        configuration = plan_owner_step(plan, member, evidence)
        projection = owner_call(plan, member, "status", configuration, evidence)
        gate, projection = run_gate(
            plan, member, configuration, projection, evidence, observe_only=observe_only
        )
        members.append(
            {
                "instance": identity,
                "node": member["node"],
                "role": member["role"],
                "owner_result": projection,
                "gate": gate,
            }
        )
    return {"id": step["id"], "action": "await", "members": members}


def run_plan(
    plan: Plan, state: Path, *, observe_only: bool = False, prepare_only: bool = False
) -> dict[str, Any]:
    require(not (observe_only and prepare_only), "PLATFORM_WORKFLOW_ACTION_INVALID")
    require(
        plan.sha256
        == fingerprint(plan.context, plan.workflow, plan.bindings, plan.templates),
        "PLATFORM_WORKFLOW_PLAN_INPUT_CHANGED",
    )
    preparations = plan.workflow.get("preparations", {})
    for identity in plan.workflow.get("gates", {}):
        gate_configuration(plan, identity)
    for step in plan.steps:
        if "native_operation" in plan.templates.get(
            step.get("configuration_ref", ""), {}
        ):
            fencing.contract(
                plan.context, step, plan.templates[step["configuration_ref"]]
            )
    require(
        not prepare_only or bool(preparations),
        "PLATFORM_WORKFLOW_PREPARATIONS_REQUIRED",
    )
    for reference, item in preparations.items():
        private_source_files(item)
        path = absolute(item["environment_file"])
        private(path)
        require(
            path.stat().st_size <= 1024**2
            and preflight.sha(path)
            == plan.templates[reference]["inputs"][
                plan.templates[reference]["env_file"]
            ],
            "PLATFORM_WORKFLOW_PREPARATION_ENV_CHANGED",
        )
    absolute(str(state))
    require(
        not any(state.is_relative_to(root) for root in plan.context.roots.values()),
        "PLATFORM_WORKFLOW_STATE_OUTSIDE_SOURCE_REQUIRED",
    )
    require(
        not any(item.is_symlink() for item in (state, *state.parents)),
        "PLATFORM_WORKFLOW_LINK_REFUSED",
    )
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(state, directory=True)
    lock_path = state / "scope.lock"
    require(not lock_path.is_symlink(), "PLATFORM_WORKFLOW_LINK_REFUSED")
    with lock_path.open("a+b") as lock:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise WorkflowError("PLATFORM_WORKFLOW_BUSY") from error
        identity = state / "deployment.json"
        if identity.exists():
            private(identity)
            require(
                preflight.read(identity).get("plan_sha256") == plan.sha256,
                "PLATFORM_WORKFLOW_EXISTING_PLAN_CHANGED",
            )
        else:
            save(
                identity,
                {
                    "plan_sha256": plan.sha256,
                    "deployment_id": plan.workflow["deployment_id"],
                },
            )
        attempt = Path(
            tempfile.mkdtemp(
                prefix="observation-" if observe_only else "apply-", dir=state
            )
        )
        rows = []
        prepared = []
        if prepare_only:
            for reference in sorted(preparations):
                outcome = configuration_call(plan, reference, "prepare", attempt)
                prepared.append({"reference": reference, "owner_result": outcome})
                save(
                    attempt / "progress.json",
                    {"plan_sha256": plan.sha256, "preparations": prepared},
                )
        for step in (() if prepare_only else plan.steps):
            if (
                observe_only
                and step["action"] == "task"
                and "native_operation" not in plan.templates[step["configuration_ref"]]
            ):
                continue
            if step["action"] == "bootstrap":
                try:
                    rows.append(
                        bootstrap.run(
                            plan, step, attempt, state, observe_only=observe_only
                        )
                    )
                except (ValueError, OSError, KeyError, TypeError) as error:
                    raise WorkflowError(
                        "PLATFORM_WORKFLOW_BOOTSTRAP_NOT_CONFIRMED"
                    ) from error
                save(
                    attempt / "progress.json",
                    {"plan_sha256": plan.sha256, "steps": rows},
                )
                continue
            if step["action"] == "await":
                rows.append(run_await(plan, step, attempt, observe_only=observe_only))
                save(
                    attempt / "progress.json",
                    {"plan_sha256": plan.sha256, "steps": rows},
                )
                continue
            configuration = plan_owner_step(plan, step, attempt)
            projection = owner_call(
                plan,
                step,
                "status" if observe_only else step["action"],
                configuration,
                attempt,
            )
            require(
                projection.get("status")
                == (
                    "OWNER_TASK_COMPLETED"
                    if step["action"] == "task"
                    else "OWNER_ROLE_RUNNING"
                ),
                "PLATFORM_WORKFLOW_OWNER_OUTCOME_NOT_CONFIRMED",
            )
            if step["action"] == "start" and not observe_only:
                projection = owner_call(plan, step, "status", configuration, attempt)
                require(
                    projection.get("status") == "OWNER_ROLE_RUNNING",
                    "PLATFORM_WORKFLOW_CURRENT_PROCESS_NOT_RUNNING",
                )
            gate = None
            if (
                step["action"] == "start"
                and not any(row["action"] == "await" for row in plan.steps)
                and step["instance"] in plan.workflow.get("gates", {})
            ):
                gate, projection = run_gate(
                    plan,
                    step,
                    configuration,
                    projection,
                    attempt,
                    observe_only=observe_only,
                )
            rows.append(
                {
                    "id": step["id"],
                    "action": step["action"],
                    "node": step["node"],
                    "role": step["role"],
                    "owner_result": projection,
                    **({"gate": gate} if gate is not None else {}),
                }
            )
            save(attempt / "progress.json", {"plan_sha256": plan.sha256, "steps": rows})
        result = {
            "status": (
                "OWNER_WORKSPACES_PREPARED"
                if prepare_only
                else (
                    "PREPARED_WORKFLOW_OBSERVED"
                    if observe_only
                    else "PREPARED_WORKFLOW_COMMANDS_COMPLETED"
                )
            ),
            "plan_sha256": plan.sha256,
            "mode": plan.workflow["mode"],
            "steps": rows,
            **({"preparations": prepared} if prepare_only else {}),
            **(
                {"declared_runtime_gates_verified": not prepare_only}
                if "gates" in plan.workflow
                else {}
            ),
            "ready_to_start": False,
            "owner_readiness_verified": False,
            "owner_quality_admission_verified": False,
            "full_platform_e2e_verified": False,
            "physical_distribution_verified": False,
            "queue_resume_issued": False,
            "inference_requested_by_controller": False,
        }
        save(attempt / "result.json", result)
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "prepare", "apply", "status"))
    parser.add_argument(
        "--lock", type=Path, default=preflight.ROOT / "dependencies/platform.lock.json"
    )
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--cosign", type=Path, required=True)
    parser.add_argument("--workflow", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--build-plan", type=Path)
    parser.add_argument("--build-result", type=Path)
    parser.add_argument("--build-state", type=Path)
    parser.add_argument("--build-inventory", type=Path)
    args = parser.parse_args()
    try:
        require(
            sys.version_info[:2] == (3, 13), "PLATFORM_WORKFLOW_PYTHON_313_REQUIRED"
        )
        context = load_context(args.lock, args.sources, args.inventory, args.cosign)
        preparation = (args.build_plan, args.build_result, args.build_state)
        require(
            all(value is None for value in preparation)
            or all(value is not None for value in preparation),
            "PLATFORM_WORKFLOW_BUILD_INPUTS_REQUIRED_TOGETHER",
        )
        require(
            args.build_inventory is None or args.build_plan is not None,
            "PLATFORM_WORKFLOW_BUILD_INPUTS_REQUIRED_TOGETHER",
        )
        if args.build_plan is not None:
            import platform_build

            try:
                build_context = context
                if args.build_inventory is not None:
                    private(args.build_inventory)
                    build_context = load_context(
                        args.lock, args.sources, args.build_inventory, args.cosign
                    )
                build_plan = platform_build.compile_plan(build_context, args.build_plan)
                context = platform_build.bind_results(
                    build_plan,
                    cast(Path, args.build_result),
                    cast(Path, args.build_state),
                    **(
                        {"startup_context": context}
                        if args.build_inventory is not None
                        else {}
                    ),
                )
            except platform_build.BuildError as error:
                # Script entrypoint and imported module may own distinct
                # WorkflowError classes; preserve the stable public code.
                raise WorkflowError(str(error)) from error
        plan = compile_plan(context, args.workflow)
        if args.action == "plan":
            result = {
                "status": "PREPARED_WORKFLOW_VALIDATED",
                "plan_sha256": plan.sha256,
                "steps": [
                    {
                        key: row[key]
                        for key in (
                            "id",
                            "action",
                            "node",
                            "role",
                            "instances",
                            "needs",
                        )
                        if key in row
                    }
                    for row in plan.steps
                ],
                "ready_to_start": False,
            }
        else:
            require(args.state is not None, "PLATFORM_WORKFLOW_STATE_REQUIRED")
            result = run_plan(
                plan,
                cast(Path, args.state),
                observe_only=args.action == "status",
                prepare_only=args.action == "prepare",
            )
    except (WorkflowError, preflight.PreflightError, fencing.FencingError) as error:
        print(json.dumps({"status": "BLOCKED", "code": str(error)}))
        return 2
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "code": "PLATFORM_WORKFLOW_INPUT_OR_ENVIRONMENT_INVALID",
                }
            )
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
