"""Bootstrap package checks moved from the retired installer; no model runtime."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit
import uuid

import platform_preflight as preflight

if TYPE_CHECKING:
    from platform_workflow import Context, Plan

NAMES = {"plan.json", "bundle.crt", "join-token", "receipt.json"}
HELPERS = (
    "tools/platform_bootstrap.py",
    "tools/platform_bootstrap_source.py",
    "tools/platform_preflight.py",
)
PROXY = """import hashlib,importlib.util,json,sys
from pathlib import Path
v=json.load(sys.stdin)
try:
 for root,files in v['sources']:
  for name,expected in files.items():
   p=Path(root)/name
   if any(x.is_symlink() for x in (p,*p.parents)) or hashlib.sha256(p.read_bytes()).hexdigest()!=expected:
    raise ValueError('source mismatch')
 sys.path.insert(0,str(Path(v['sources'][0][0])/'tools'))
 import platform_bootstrap_source as source
 spec=importlib.util.spec_from_file_location('pinned_execution',str(Path(v['sources'][1][0])/'tools/node_execution.py'))
 execution=importlib.util.module_from_spec(spec)
 spec.loader.exec_module(execution)
 result=source.target(v['value'],execution)
 print(json.dumps(result))
except Exception:
 print(json.dumps({'status':'BLOCKED','code':'PLATFORM_BOOTSTRAP_TARGET_UNVERIFIED'}))
 sys.exit(2)
"""
CLIENT = """import importlib.util,json,shlex,subprocess,sys
from pathlib import Path
v=json.load(sys.stdin)
spec=importlib.util.spec_from_file_location('pinned_execution',str(Path(v['infrastructure'])/'tools/node_execution.py'))
execution=importlib.util.module_from_spec(spec);spec.loader.exec_module(execution)
command=([sys.executable,'-I','-S','-B','-c',v['proxy']] if v['binding']=={'kind':'local'} else execution.ssh_command(v['binding'],program=v['proxy']))
if v['binding']!={'kind':'local'}: command[-1]=shlex.join(['python3.13','-I','-S','-B','-c',v['proxy']])
r=subprocess.run(command,input=json.dumps(v['envelope']).encode(),capture_output=True,timeout=900,check=False)
if r.returncode or len(r.stdout)>360000: sys.exit(2)
sys.stdout.buffer.write(r.stdout)
"""


def require(value: bool, code: str) -> None:
    if not value:
        raise ValueError("PLATFORM_BOOTSTRAP_" + code)


def definitions(
    context: Context, workflow: dict[str, Any], templates: dict[str, Any]
) -> dict[str, Any]:
    """Validate the whole optional bootstrap scope before any SDK effect."""
    import platform_workflow as wf

    if "bootstraps" not in workflow:
        return {}
    for name in HELPERS:
        expected = context.manifests["research-platform"]["files"][name]["sha256"]
        require(
            preflight.sha(context.roots["research-platform"] / name) == expected
            and preflight.sha(Path(__file__).with_name(Path(name).name)) == expected,
            "HELPER_CHANGED",
        )
    nodes = {row["id"]: row for row in context.inventory["nodes"]}
    instances = {row["id"]: row for row in context.inventory["instances"]}
    selected = workflow["bootstraps"]
    require(
        isinstance(selected, dict)
        and set(selected)
        == {row["identity"]["configuration_ref"] for row in nodes.values()},
        "COVERAGE_INVALID",
    )
    result: dict[str, Any] = {}
    operations: set[str] = set()
    identities: set[str] = set()
    projects: set[tuple[str, str]] = set()
    requests = []
    for node_id, node in nodes.items():
        require(
            "research-platform" in workflow["nodes"][node_id]["source_roots"],
            "CONTROLLER_SOURCE_REQUIRED_ON_AGENT_NODE",
        )
        reference = node["identity"]["configuration_ref"]
        path = wf.absolute(selected[reference])
        wf.private(path)
        require(
            "sha256:" + preflight.sha(path) == node["identity"]["configuration_sha256"],
            "DEFINITION_CHANGED",
        )
        definition = preflight.read(path)
        require(
            set(definition) == {"schema_version", "registrations"}
            and type(definition["schema_version"]) is int
            and definition["schema_version"] == 1,
            "DEFINITION_INVALID",
        )
        rows = definition["registrations"]
        require(
            isinstance(rows, list) and 0 < len(rows) <= 128, "REGISTRATIONS_INVALID"
        )
        for row in rows:
            require(
                isinstance(row, dict)
                and set(row)
                == {
                    "server_instance",
                    "server_project",
                    "agent_project",
                    "runtime_image",
                    "installer_image",
                    "request",
                    "docker_socket_approval",
                },
                "REGISTRATION_INVALID",
            )
            require(
                row["docker_socket_approval"] == "operator-root-equivalent-v1",
                "SOCKET_APPROVAL_REQUIRED",
            )
            for key in ("server_project", "agent_project"):
                require(
                    isinstance(row[key], str)
                    and re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", row[key]) is not None,
                    "PROJECT_INVALID",
                )
            for key in ("runtime_image", "installer_image"):
                require(
                    isinstance(row[key], str)
                    and re.fullmatch(
                        r"(?:sha256:[a-f0-9]{64}|[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64})",
                        row[key],
                    )
                    is not None,
                    "IMAGE_PIN_REQUIRED",
                )
            server_id, separator, endpoint_name = node["identity"][
                "server_endpoint"
            ].partition(":")
            require(
                bool(separator)
                and row["server_instance"] == server_id
                and server_id in instances,
                "SERVER_SCOPE_INVALID",
            )
            server = instances[server_id]
            require(
                server["role"] == "platform-infrastructure/spire-server"
                and row["runtime_image"] == server["image"],
                "SERVER_RELEASE_INVALID",
            )
            require(
                templates[server["configuration_ref"]]["project"]
                == row["server_project"],
                "SERVER_PROJECT_MISMATCH",
            )
            source_node = workflow["nodes"][server["node"]]
            require(
                "research-platform" in source_node["source_roots"],
                "CONTROLLER_SOURCE_REQUIRED_ON_SERVER_NODE",
            )
            endpoints = [
                item
                for item in server["endpoints"]
                if item["name"] == endpoint_name and item["protocol"] == "tls"
            ]
            require(len(endpoints) == 1, "SERVER_ENDPOINT_INVALID")
            endpoint = urlsplit(endpoints[0]["url"])
            request = row["request"]
            require(
                isinstance(request, dict)
                and request.get("server_address") == endpoint.hostname
                and request.get("server_port", 8081) == endpoint.port,
                "SERVER_ADDRESS_MISMATCH",
            )
            require(
                row["agent_project"] != row["server_project"]
                or node_id != server["node"],
                "PROJECT_CONFLICT",
            )
            require(
                (node_id, row["agent_project"]) not in projects,
                "AGENT_PROJECT_DUPLICATE",
            )
            projects.add((node_id, row["agent_project"]))
            for instance in instances.values():
                if (
                    instance["node"] == node_id
                    and templates[instance["configuration_ref"]]["project"]
                    == row["agent_project"]
                ):
                    require(
                        instance["role"] == "platform-infrastructure/spire-agent"
                        and instance["image"] == row["runtime_image"],
                        "AGENT_RUNTIME_PROJECT_CONFLICT",
                    )
            for key, seen in (("operation_id", operations), ("node_id", identities)):
                require(
                    isinstance(request.get(key), str)
                    and str(uuid.UUID(request[key])) == request[key]
                    and request[key] not in seen,
                    "REGISTRATION_ID_DUPLICATE_OR_INVALID",
                )
                seen.add(request[key])
            requests.append(request)
        result[node_id] = definition
    # Reuse the exact pinned provider validator rather than maintaining a second
    # registration schema in the controller. This is a pure validation call.
    root = context.roots["infrastructure"]
    for name, item in context.manifests["infrastructure"]["files"].items():
        if name.startswith("spire/src/"):
            require(
                preflight.sha(root / name) == item["sha256"],
                "PROVIDER_VALIDATOR_CHANGED",
            )
    command = "import json,sys;sys.path.insert(0,sys.argv[1]);from aelev_spire.operator import validate;[validate(v) for v in json.load(sys.stdin)]"
    try:
        checked = subprocess.run(
            [sys.executable, "-I", "-B", "-c", command, str(root / "spire/src")],
            input=json.dumps(requests).encode(),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("PLATFORM_BOOTSTRAP_PROVIDER_VALIDATION_UNVERIFIED") from None
    require(checked.returncode == 0, "PROVIDER_REQUEST_INVALID")
    return result


def call(
    plan: Plan, node_id: str, value: dict[str, Any], evidence: Path
) -> dict[str, Any]:
    """Private data pipe using the existing SDK SSH policy; never SDK logs."""
    node = plan.workflow["nodes"][node_id]
    inventory_node = next(
        row for row in plan.context.inventory["nodes"] if row["id"] == node_id
    )
    sources = []
    for source, names in (
        ("research-platform", HELPERS),
        ("infrastructure", ("tools/node_execution.py",)),
    ):
        hashes = {
            name: plan.context.manifests[source]["files"][name]["sha256"]
            for name in names
        }
        for name, checksum in hashes.items():
            require(
                preflight.sha(plan.context.roots[source] / name) == checksum,
                "HELPER_CHANGED",
            )
        sources.append([node["source_roots"][source], hashes])
    payload = {
        "infrastructure": str(plan.context.roots["infrastructure"]),
        "binding": plan.bindings[inventory_node["executor"]["reference"]],
        "proxy": PROXY,
        "envelope": {"sources": sources, "value": value},
    }
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", CLIENT],
            input=preflight.canonical(payload),
            capture_output=True,
            env=preflight.environment(),
            timeout=930,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("PLATFORM_BOOTSTRAP_TRANSPORT_UNKNOWN_RECONCILE") from None
    require(
        result.returncode == 0 and len(result.stdout) <= 360000, "TRANSPORT_UNVERIFIED"
    )
    output = object_value(json.loads(result.stdout))
    require(output.get("status") != "BLOCKED", "SOURCE_UNVERIFIED")
    # Do not write this response into public transport diagnostics. The caller
    # decodes it directly into closed 0600 SDK input files.
    return output


def binding(plan: Plan, node_id: str) -> dict[str, Any]:
    row = next(
        item for item in plan.context.inventory["nodes"] if item["id"] == node_id
    )
    return plan.bindings[row["executor"]["reference"]]


def request(
    plan: Plan,
    node_id: str,
    operation: str,
    arguments: list[str],
    inputs: dict[str, str],
    initial: str,
) -> dict[str, Any]:
    node = plan.workflow["nodes"][node_id]
    return {
        "schema_version": 1,
        "operation": operation,
        "source_root": node["source_roots"]["infrastructure"],
        "source_files": {
            name: row["sha256"]
            for name, row in plan.context.manifests["infrastructure"]["files"].items()
        },
        "state_root": str(Path(node["journal_root"]) / "spire-bootstrap"),
        "procedure": "spire-install",
        "arguments": arguments,
        "inputs": inputs,
        "environment": {
            **node["environment"],
            "DRP_SPIRE_DOCKER_SOCKET_APPROVAL": "operator-root-equivalent-v1",
            "AELEV_INFRASTRUCTURE_SPIRE_INITIAL_INPUT": initial,
        },
        "timeout_seconds": 720,
    }


def run(
    plan: Plan, step: dict[str, Any], evidence: Path, state: Path, *, observe_only: bool
) -> dict[str, Any]:
    import platform_workflow as wf

    definition = definitions(plan.context, plan.workflow, plan.templates)[step["node"]]
    outcomes = []
    for registration in definition["registrations"]:
        approved = registration["request"]
        operation = str(
            uuid.uuid5(
                uuid.UUID(plan.workflow["deployment_id"]),
                step["id"] + "/" + approved["operation_id"],
            )
        )
        saved = state / ("bootstrap-" + operation + ".json")
        if saved.exists():
            wf.private(saved)
            retained = preflight.read(saved)
            require(
                set(retained) == {"plan_sha256", "execution"}
                and retained["plan_sha256"] == plan.sha256,
                "RETAINED_PLAN_CHANGED",
            )
            execution = retained["execution"]
            initial = execution["environment"][
                "AELEV_INFRASTRUCTURE_SPIRE_INITIAL_INPUT"
            ]
            require(
                Path(initial).name == "payload"
                and Path(initial).parent.parent
                == Path(plan.workflow["nodes"][step["node"]]["artifact_root"]),
                "RETAINED_INPUT_SCOPE_CHANGED",
            )
            require(
                set(execution["inputs"])
                == {str(Path(initial) / name) for name in NAMES}
                and all(
                    isinstance(value, str)
                    and re.fullmatch(r"[a-f0-9]{64}", value) is not None
                    for value in execution["inputs"].values()
                ),
                "RETAINED_INPUT_SCOPE_CHANGED",
            )
            require(
                execution
                == request(
                    plan,
                    step["node"],
                    operation,
                    [
                        "agent",
                        registration["agent_project"],
                        registration["runtime_image"],
                        registration["installer_image"],
                        "--exported-bootstrap",
                        "--bootstrap-operation",
                        approved["operation_id"],
                    ],
                    execution["inputs"],
                    initial,
                ),
                "RETAINED_REQUEST_CHANGED",
            )
        else:
            require(not observe_only, "NOT_INSTALLED")
            server = next(
                row
                for row in plan.context.inventory["instances"]
                if row["id"] == registration["server_instance"]
            )
            source_node = server["node"]
            package_root = Path(tempfile.mkdtemp(prefix="registration-", dir=evidence))
            wf.save(package_root / "request.json", approved)
            scope = "bootstrap-request-" + operation
            delivered = wf.deliver_files(
                plan, source_node, scope, package_root, ["request.json"], evidence
            )
            initial = delivered["path"]
            inputs = {
                str(Path(initial) / "request.json"): preflight.sha(
                    package_root / "request.json"
                )
            }
            arguments = [
                "authorize",
                registration["server_project"],
                registration["runtime_image"],
                registration["installer_image"],
            ]
            authorization = request(
                plan,
                source_node,
                str(uuid.uuid5(uuid.UUID(operation), "authorize")),
                arguments,
                inputs,
                initial,
            )
            result = wf.sdk(
                plan,
                {
                    "action": "execute",
                    "binding": binding(plan, source_node),
                    "request": authorization,
                },
                evidence,
            )
            require(
                result.get("status") == "COMMAND_SUCCEEDED",
                "AUTHORIZATION_NOT_CONFIRMED_RECONCILE",
            )
            export_request = {
                **authorization,
                "arguments": ["export-bootstrap", *arguments[1:]],
            }
            encoded = call(
                plan,
                source_node,
                {
                    "action": "collect",
                    "execution": export_request,
                    "registration": approved,
                },
                evidence,
            )
            files = decode(encoded, approved)
            require(
                time.time() < json.loads(files["receipt.json"])["expires_at"],
                "INITIAL_AUTHORIZATION_EXPIRED",
            )
            package_root = Path(
                tempfile.mkdtemp(prefix="bootstrap-package-", dir=evidence)
            )
            for name, raw in files.items():
                with (package_root / name).open("xb") as output:
                    os.chmod(output.name, 0o600)
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
            delivered = wf.deliver_files(
                plan,
                step["node"],
                "bootstrap-agent-" + operation,
                package_root,
                sorted(NAMES),
                evidence,
            )
            initial = delivered["path"]
            inputs = {
                str(Path(initial) / name): hashlib.sha256(raw).hexdigest()
                for name, raw in files.items()
            }
            execution = request(
                plan,
                step["node"],
                operation,
                [
                    "agent",
                    registration["agent_project"],
                    registration["runtime_image"],
                    registration["installer_image"],
                    "--exported-bootstrap",
                    "--bootstrap-operation",
                    approved["operation_id"],
                ],
                inputs,
                initial,
            )
            # Persist exact invocation before the first agent side effect. Unknown
            # results never trigger token renewal, recopy or a second mutation.
            wf.save(saved, {"plan_sha256": plan.sha256, "execution": execution})
        result = wf.sdk(
            plan,
            {
                "action": "status",
                "binding": binding(plan, step["node"]),
                "request": execution,
            },
            evidence,
        )
        if result.get("status") == "NOT_OBSERVED" and not observe_only:
            result = wf.sdk(
                plan,
                {
                    "action": "execute",
                    "binding": binding(plan, step["node"]),
                    "request": execution,
                },
                evidence,
            )
        require(
            result.get("status") == "COMMAND_SUCCEEDED",
            "AGENT_RESULT_NOT_CONFIRMED_RECONCILE",
        )
        # Current health is read from the assigned node, independently of the
        # historic install receipt and of initial token expiry.
        deadline = time.monotonic() + (0 if observe_only else 90)
        while True:
            agent = call(
                plan,
                step["node"],
                {
                    "action": "agent-status",
                    "project": registration["agent_project"],
                    "image": registration["runtime_image"],
                    "environment": plan.workflow["nodes"][step["node"]]["environment"],
                },
                evidence,
            )
            if agent["health"] == "healthy":
                break
            require(time.monotonic() < deadline, "AGENT_NOT_HEALTHY")
            time.sleep(2)
        outcomes.append(
            {
                "operation_id": approved["operation_id"],
                "node_id": approved["node_id"],
                "agent": agent,
            }
        )
    return {
        "id": step["id"],
        "action": "bootstrap",
        "node": step["node"],
        "registrations": outcomes,
    }


def object_value(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("PLATFORM_BOOTSTRAP_OBJECT_REQUIRED")
    return cast(dict[str, Any], value)


def decode(value: Any, request: dict[str, Any]) -> dict[str, bytes]:
    """Bind a privately supplied package to the canonical own registration.

    Expiry is enforced by the provider before initial attestation. An already
    attested agent repeats using its retained node state, not the initial token.
    No token, certificate bytes or exception text may enter a public receipt.
    """
    try:
        members = object_value(value)
        if set(members) != NAMES:
            raise ValueError
        files: dict[str, bytes] = {}
        for name, encoded in members.items():
            if not isinstance(encoded, str) or len(encoded) > 87384:
                raise ValueError
            raw = base64.b64decode(encoded, validate=True)
            if not 0 < len(raw) <= 65536:
                raise ValueError
            files[name] = raw
        receipt = object_value(json.loads(files["receipt.json"]))
        expected = {
            "owner": "infrastructure-spire",
            "schema_version": 1,
            "kind": "agent-bootstrap-export",
            "resource_owner": request["resource_owner"],
            "operation_id": request["operation_id"],
            "node_id": request["node_id"],
            "request_digest": hashlib.sha256(
                json.dumps(request, sort_keys=True).encode()
            ).hexdigest(),
            "files": {
                name: hashlib.sha256(raw).hexdigest()
                for name, raw in files.items()
                if name != "receipt.json"
            },
        }
        expires = receipt.get("expires_at")
        if (
            set(receipt) != {*expected, "expires_at"}
            or any(receipt.get(k) != v for k, v in expected.items())
            or type(receipt["schema_version"]) is not int
            or not isinstance(expires, float | int)
            or isinstance(expires, bool)
            or not math.isfinite(expires)
            or expires <= 0
        ):
            raise ValueError
        plan = {
            key: request[key]
            for key in (
                "owner",
                "schema_version",
                "environment",
                "trust_domain",
                "spiffe_id",
                "node_id",
                "server_address",
                "svid_ttl_seconds",
                "policy_mountpoints",
            )
            if key in request
        } | {"server_port": request.get("server_port", 8081)}
        if object_value(json.loads(files["plan.json"])) != plan:
            raise ValueError
        return files
    except (ValueError, TypeError, KeyError):
        raise ValueError("PLATFORM_BOOTSTRAP_PACKAGE_INVALID") from None


def read(root: Path) -> dict[str, str]:
    """Never mount or inspect SPIRE registration, audit, CA or node storage."""
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("PLATFORM_BOOTSTRAP_EXPORT_PATH_INVALID")
    if stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("PLATFORM_BOOTSTRAP_EXPORT_PATH_INVALID")
    result: dict[str, str] = {}
    for name in sorted(NAMES):
        path = root / name
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= 65536
        ):
            raise ValueError("PLATFORM_BOOTSTRAP_EXPORT_FILE_INVALID")
        result[name] = base64.b64encode(path.read_bytes()).decode()
    return result
