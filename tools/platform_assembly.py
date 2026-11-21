"""Assemble complete private owner inputs through the existing workflow APIs.

No issuer, owner runtime effect or node executor is implemented here. Real
build-receipt observations remain the existing platform_build.bind_results API.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any, cast
import uuid

import platform_build as build
import platform_preflight as preflight
import platform_readiness as readiness
import platform_workflow as workflow
import platform_fencing as fencing

MIB = 1024**2
IDENTIFIER = re.compile(r"[a-z][a-z0-9_.-]{0,95}\Z")
IMAGE = re.compile(
    r"(?:sha256:[a-f0-9]{64}|[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64})\Z"
)
HEX = re.compile(r"[a-f0-9]{64}\Z")
ENVIRONMENT_KEY = re.compile(r"[A-Z][A-Z0-9_]*\Z")
REQUIRED_VARIABLE = re.compile(r"(?<!\$)\$\{([A-Z][A-Z0-9_]*)(:\?|\?)")
SECRET_NAME = re.compile(
    r"(?:^|_)(?:PASSWORD|TOKEN|SECRET|API_KEY|PRIVATE_KEY)(?:_VALUE)?$"
)
SECRET_FILE_SUFFIXES = (
    "_FILE",
    "_ROOT",
    "_DIRECTORY",
    "_PATH",
    "_SOURCE",
    "_GID",
    "_UID",
)
TOP_FIELDS = {
    "schema_version",
    "mode",
    "deployment_id",
    "input_root",
    "bindings",
    "nodes",
    "instances",
    "tasks",
    "bootstraps",
    "barriers",
    "connections",
}
CONFIG_FIELDS = {
    "project",
    "workspace",
    "recipes",
    "environment_file",
    "private_files",
    "image_bindings",
    "needs",
}
INSTANCE_FIELDS = CONFIG_FIELDS | {"credentials", "state", "endpoints", "gate"}
TASK_FIELDS = CONFIG_FIELDS | {"node", "role", "image"}
NATIVE_TASK_FIELDS = {"node", "role", "image", "recipes", "native_operation", "needs"}


class AssemblyError(ValueError):
    """A bounded code; owner input bytes never form a diagnostic."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise AssemblyError("PLATFORM_ASSEMBLY_" + code)


def mapping(value: Any, code: str) -> dict[str, Any]:
    require(isinstance(value, dict), code)
    return cast(dict[str, Any], value)


def absolute(value: Any) -> Path:
    require(isinstance(value, str), "PATH_INVALID")
    path = Path(value)
    require(
        path.is_absolute() and ".." not in path.parts and str(path) == value,
        "PATH_INVALID",
    )
    return path


def no_links(path: Path) -> None:
    require(not any(p.is_symlink() for p in (path, *path.parents)), "LINK_REFUSED")


def overlaps(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def identifier(value: Any) -> str:
    require(
        isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None, "ID_INVALID"
    )
    return cast(str, value)


def step_id(prefix: str, identity: str) -> str:
    value = prefix + "." + identity
    return (
        value
        if len(value) <= 96
        else prefix + "." + hashlib.sha256(identity.encode()).hexdigest()
    )


def start_step_id(identity: str) -> str:
    return step_id("start", identity)


def bootstrap_step_id(identity: str) -> str:
    return step_id("bootstrap", identity)


def dependencies(value: Any) -> list[str]:
    require(isinstance(value, list), "DEPENDENCIES_INVALID")
    result = [identifier(item) for item in value]
    require(len(result) == len(set(result)), "DEPENDENCIES_INVALID")
    return result


def immutable(value: Any) -> str:
    require(
        isinstance(value, str) and IMAGE.fullmatch(value) is not None, "IMAGE_INVALID"
    )
    return cast(str, value)


@dataclass(frozen=True)
class Arguments:
    lock: Path
    sources: Path
    inventory: Path
    cosign: Path
    assembly: Path
    output: Path
    build_plan: Path | None = None
    build_result: Path | None = None
    build_state: Path | None = None
    build_inventory: Path | None = None


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    signature: tuple[int, ...]
    sha256: str
    limit: int
    private: bool


def file_signature(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


class Inputs:
    """Bound actual bytes/inodes before any generated metadata is written."""

    def __init__(self) -> None:
        self.records: dict[Path, FileSnapshot] = {}

    def read(
        self,
        path: Path,
        *,
        limit: int = MIB,
        private: bool = True,
        expected: str | None = None,
    ) -> bytes:
        path = absolute(str(path))
        no_links(path)
        if private:
            workflow.private(path)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(path, flags)
        try:
            before = os.fstat(descriptor)
            require(
                stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                "REGULAR_SINGLE_LINK_REQUIRED",
            )
            require(0 < before.st_size <= limit, "FILE_SIZE_INVALID")
            if private:
                require(
                    before.st_uid == os.getuid() and before.st_mode & 0o077 == 0,
                    "PRIVATE_INPUT_REQUIRED",
                )
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = os.read(descriptor, min(65536, limit + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                require(size <= limit, "FILE_SIZE_INVALID")
            after = os.fstat(descriptor)
            require(file_signature(before) == file_signature(after), "INPUT_CHANGED")
        finally:
            os.close(descriptor)
        no_links(path)
        require(file_signature(path.stat()) == file_signature(before), "INPUT_CHANGED")
        body = b"".join(chunks)
        checksum = hashlib.sha256(body).hexdigest()
        if expected is not None:
            require(
                isinstance(expected, str) and HEX.fullmatch(expected) is not None,
                "DIGEST_INVALID",
            )
            require(checksum == expected, "INPUT_DIGEST_MISMATCH")
        record = FileSnapshot(path, file_signature(before), checksum, limit, private)
        if path in self.records:
            old = self.records[path]
            require(
                old.signature == record.signature and old.sha256 == checksum,
                "INPUT_CHANGED",
            )
            record = FileSnapshot(
                path,
                old.signature,
                checksum,
                min(limit, old.limit),
                private or old.private,
            )
        self.records[path] = record
        return body

    def pinned(
        self, value: Any, *, root: Path | None = None, limit: int = MIB
    ) -> tuple[Path, bytes]:
        row = mapping(value, "PINNED_FILE_INVALID")
        require(set(row) == {"path", "sha256"}, "PINNED_FILE_INVALID")
        path = absolute(row["path"])
        if root is not None:
            require(
                path.is_relative_to(root) and path != root, "OWNER_INPUT_OUTSIDE_ROOT"
            )
        return path, self.read(path, limit=limit, expected=row["sha256"])

    def unchanged(self) -> None:
        for record in tuple(self.records.values()):
            self.read(
                record.path,
                limit=record.limit,
                private=record.private,
                expected=record.sha256,
            )

    def fingerprint(self) -> str:
        return workflow.digest(
            {str(p): r.sha256 for p, r in sorted(self.records.items())}
        )


class Output:
    """Create exclusively and remove only unchanged objects created by this call."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.created: list[tuple[Path, tuple[int, int], bool]] = []

    def directory(self, path: Path) -> None:
        path.mkdir(mode=0o700)
        info = path.stat()
        self.created.append((path, (info.st_dev, info.st_ino), True))

    def owned(self, path: Path, *, directory: bool = False) -> None:
        no_links(path)
        info = path.lstat()
        require(
            (path, (info.st_dev, info.st_ino), directory) in self.created
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600)
            and (
                stat.S_ISDIR(info.st_mode)
                if directory
                else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            ),
            "OUTPUT_CHANGED",
        )

    def write(self, relative: str, body: bytes) -> Path:
        self.owned(self.root, directory=True)
        path = self.root / relative
        require(path.parent == self.root, "OUTPUT_CHILD_INVALID")
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        info = os.fstat(descriptor)
        self.created.append((path, (info.st_dev, info.st_ino), False))
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        return path

    def json(self, relative: str, value: dict[str, Any]) -> Path:
        return self.write(relative, preflight.canonical(value) + b"\n")

    def finish(self) -> None:
        self.owned(self.root, directory=True)
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def cleanup(self) -> None:
        for path, identity, directory in reversed(self.created):
            try:
                info = path.lstat()
                if (
                    (info.st_dev, info.st_ino) != identity
                    or info.st_uid != os.getuid()
                    or stat.S_ISLNK(info.st_mode)
                    or info.st_mode & 0o077
                ):
                    continue
                if directory and stat.S_ISDIR(info.st_mode):
                    path.rmdir()
                elif (
                    not directory and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                ):
                    path.unlink()
            except (FileNotFoundError, OSError):
                # A changed/nonempty object is retained; never recursively remove it.
                continue


def read_json(inputs: Inputs, path: Path, *, private: bool = True) -> dict[str, Any]:
    body = inputs.read(path, limit=4 * MIB, private=private)

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            require(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    return mapping(json.loads(body, object_pairs_hook=unique), "JSON_OBJECT_REQUIRED")


def environment(body: bytes) -> dict[str, str]:
    require(b"\0" not in body, "ENV_INVALID")
    try:
        lines = body.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise AssemblyError("PLATFORM_ASSEMBLY_ENV_INVALID") from None
    result: dict[str, str] = {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        require(
            bool(separator)
            and ENVIRONMENT_KEY.fullmatch(key) is not None
            and key not in result
            and "$" not in value
            and "\r" not in value
            and not value.startswith(("'", '"')),
            "ENV_LITERAL_REQUIRED",
        )
        require(
            not SECRET_NAME.search(key) or key.endswith(SECRET_FILE_SUFFIXES),
            "PLAINTEXT_SECRET_ENV_REFUSED",
        )
        result[key] = value
    return result


def role_index(context: workflow.Context) -> dict[str, tuple[str, dict[str, Any]]]:
    return {
        catalog["product"] + "/" + role["id"]: (source, role)
        for source, catalog in context.catalogs.items()
        for role in catalog["roles"]
    }


def selected_context_identity(context: workflow.Context) -> dict[str, Any]:
    return {
        "lock": context.lock,
        "roots": {k: str(v) for k, v in context.roots.items()},
        "manifests": context.manifests,
        "catalogs": context.catalogs,
    }


def image_alias(
    value: Any,
    *,
    target_node: str,
    target_role: str,
    context: workflow.Context,
    original: workflow.Context,
    task: bool,
) -> str:
    row = mapping(value, "IMAGE_ALIAS_INVALID")
    require(
        len(row) == 1 and next(iter(row)) in {"instance", "tool"}, "IMAGE_ALIAS_INVALID"
    )
    roles = role_index(context)
    require(target_role in roles, "ROLE_UNKNOWN")
    target_source, target = roles[target_role]
    nodes = {n["id"]: n for n in context.inventory["nodes"]}
    require(target_node in nodes, "NODE_UNKNOWN")
    if "instance" in row:
        identity = row["instance"]
        instances = {r["id"]: r for r in context.inventory["instances"]}
        source_instances = {r["id"]: r for r in original.inventory["instances"]}
        require(
            isinstance(identity, str)
            and identity in instances
            and identity in source_instances,
            "IMAGE_ALIAS_UNKNOWN",
        )
        source = instances[identity]
        source_name, owner = roles[source["role"]]
        require(
            source["node"] == target_node
            and source_name == target_source
            and owner["owner"] == target["owner"],
            "IMAGE_ALIAS_BINDING_MISMATCH",
        )
        require(not task or not owner.get("opaque", False), "OPAQUE_TASK_IMAGE_REFUSED")
        old = source_instances[identity]
        if "build" in old:
            require(
                context.build_preparation is not None and "build" not in source,
                "BUILD_RECEIPT_REQUIRED",
            )
            preparation = mapping(context.build_preparation, "BUILD_RECEIPT_REQUIRED")
            require(
                preparation.get("result_sha256") is not None, "BUILD_RECEIPT_REQUIRED"
            )
        else:
            require(source.get("image") == old.get("image"), "NONBUILD_IMAGE_CHANGED")
        return immutable(source.get("image"))
    preparation = mapping(context.build_preparation, "TOOL_RECEIPT_REQUIRED")
    tools = mapping(preparation.get("tool_images"), "TOOL_RECEIPT_REQUIRED")
    identity = row["tool"]
    require(isinstance(identity, str) and identity in tools, "IMAGE_ALIAS_UNKNOWN")
    tool = mapping(tools[identity], "TOOL_RECEIPT_REQUIRED")
    require(
        tool.get("node") == target_node
        and tool.get("source") == target_source
        and tool.get("owner") == target["owner"]
        and tool.get("platform") == nodes[target_node]["platform"]
        and (not task or tool.get("role") == target_role)
        and isinstance(tool.get("node_receipt_sha256"), str)
        and HEX.fullmatch(tool["node_receipt_sha256"]) is not None,
        "TOOL_ALIAS_BINDING_MISMATCH",
    )
    tool_role = tool.get("role")
    require(
        tool_role in roles and roles[tool_role][1]["kind"] == "operation",
        "TOOL_ALIAS_BINDING_MISMATCH",
    )
    return immutable(tool.get("native_image_id"))


def alias_scope(
    value: Any,
    *,
    node: str,
    role_name: str,
    context: workflow.Context,
    tools: dict[str, Any],
    task: bool,
) -> None:
    """Validate references before any target receipt observation; no image is fabricated."""
    row = mapping(value, "IMAGE_ALIAS_INVALID")
    require(
        len(row) == 1 and next(iter(row)) in {"instance", "tool"}, "IMAGE_ALIAS_INVALID"
    )
    roles = role_index(context)
    source_name, target = roles[role_name]
    if "instance" in row:
        selected = {r["id"]: r for r in context.inventory["instances"]}
        name = row["instance"]
        require(isinstance(name, str) and name in selected, "IMAGE_ALIAS_UNKNOWN")
        source = selected[name]
        owner_source, owner = roles[source["role"]]
        require(
            source["node"] == node
            and owner_source == source_name
            and owner["owner"] == target["owner"],
            "IMAGE_ALIAS_BINDING_MISMATCH",
        )
        require(not task or not owner.get("opaque", False), "OPAQUE_TASK_IMAGE_REFUSED")
    else:
        name = row["tool"]
        require(isinstance(name, str) and name in tools, "IMAGE_ALIAS_UNKNOWN")
        tool = tools[name]
        require(
            tool["node"] == node
            and tool["source"] == source_name
            and tool["owner"] == target["owner"]
            and (not task or tool["role"] == role_name),
            "TOOL_ALIAS_BINDING_MISMATCH",
        )


@dataclass(frozen=True)
class Configuration:
    key: str
    node: str
    role: str
    source: str
    owner: str
    reference: str
    template: dict[str, Any]
    environment: bytes
    private_files: dict[str, Any]
    task_image: str | None


@dataclass(frozen=True)
class Prepared:
    original: workflow.Context
    bound: workflow.Context
    spec: dict[str, Any]
    configurations: tuple[Configuration, ...]
    inventory: dict[str, Any]
    steps: tuple[dict[str, Any], ...]
    binding_paths: dict[str, str]
    bootstrap_paths: dict[str, str]
    build_plan: workflow.Plan | None


def control_context(
    arguments: Arguments, inputs: Inputs, spec: dict[str, Any]
) -> tuple[workflow.Context, workflow.Context, workflow.Plan | None]:
    for path, private in (
        (arguments.lock, False),
        (arguments.sources, False),
        (arguments.inventory, True),
        (arguments.assembly, True),
        (arguments.cosign, False),
    ):
        inputs.read(
            path,
            limit=256 * MIB if path == arguments.cosign else 4 * MIB,
            private=private,
        )
    original = workflow.load_context(
        arguments.lock, arguments.sources, arguments.inventory, arguments.cosign
    )
    group = (arguments.build_plan, arguments.build_result, arguments.build_state)
    require(
        all(p is None for p in group) or all(p is not None for p in group),
        "BUILD_INPUTS_REQUIRED_TOGETHER",
    )
    require(
        arguments.build_inventory is None or arguments.build_plan is not None,
        "BUILD_INPUTS_REQUIRED_TOGETHER",
    )
    if arguments.build_plan is None:
        require(
            all("build" not in r for r in original.inventory["instances"]),
            "BUILD_RECEIPT_REQUIRED",
        )
        precheck_inputs(arguments, inputs, spec, original, None)
        return original, original, None
    inputs.read(arguments.build_plan, limit=4 * MIB)
    inputs.read(cast(Path, arguments.build_result), limit=4 * MIB)
    workflow.private(cast(Path, arguments.build_state), directory=True)
    build_context = original
    if arguments.build_inventory is not None:
        inputs.read(arguments.build_inventory, limit=4 * MIB)
        build_context = workflow.load_context(
            arguments.lock,
            arguments.sources,
            arguments.build_inventory,
            arguments.cosign,
        )
    build_plan = build.compile_plan(build_context, arguments.build_plan)
    precheck_inputs(arguments, inputs, spec, original, build_plan)
    bound = build.bind_results(
        build_plan,
        cast(Path, arguments.build_result),
        cast(Path, arguments.build_state),
        **(
            {"startup_context": original}
            if arguments.build_inventory is not None
            else {}
        ),
    )
    return original, bound, build_plan


def validate_root(path: Path) -> None:
    no_links(path)
    workflow.private(path, directory=True)
    require(path.is_dir(), "INPUT_ROOT_INVALID")


def validate_output(
    path: Path, input_root: Path, context: workflow.Context, nodes: dict[str, Any]
) -> None:
    path = absolute(str(path))
    no_links(path)
    require(not path.exists(), "OUTPUT_EXISTS")
    workflow.private(path.parent, directory=True)
    for other in [input_root, *context.roots.values()]:
        require(not overlaps(path, other), "OUTPUT_SCOPE_CONFLICT")
    for node in nodes.values():
        for name in ("artifact_root", "journal_root"):
            other = absolute(node[name])
            require(
                not overlaps(path, other) and not overlaps(input_root, other),
                "OUTPUT_SCOPE_CONFLICT",
            )
        for name in node["source_roots"].values():
            require(
                not overlaps(path, absolute(name))
                and not overlaps(input_root, absolute(name)),
                "OUTPUT_SCOPE_CONFLICT",
            )


def check_gate(
    inputs: Inputs, gate: Any, instance: dict[str, Any], mode: str, root: Path
) -> None:
    value = mapping(gate, "GATE_INVALID")
    if value.get("kind") == "http" and value.get("tls") is not None:
        tls = mapping(value["tls"], "GATE_INVALID")
        inputs.pinned(tls.get("ca"), root=root)
        if tls.get("client") is not None:
            client = mapping(tls["client"], "GATE_INVALID")
            inputs.pinned(client.get("certificate"), root=root)
            inputs.pinned(client.get("key"), root=root)
    readiness.validate(value, instance, mode)


def check_placement(
    context: workflow.Context, inventory: dict[str, Any], inputs: Inputs
) -> None:
    """Delegate final owner bindings to the pinned, effect-free SDK validator."""
    root = context.roots["infrastructure"]
    validator = root / "tools/placement.py"
    inputs.read(
        validator,
        limit=4 * MIB,
        private=False,
        expected=context.manifests["infrastructure"]["files"]["tools/placement.py"][
            "sha256"
        ],
    )
    command = [sys.executable, "-I", "-B", str(validator), "plan", "--inventory"]
    for source in preflight.SOURCE_REPOSITORIES:
        catalog = context.roots[source] / "deployment-catalog.json"
        body = inputs.read(
            catalog,
            limit=4 * MIB,
            private=False,
            expected=context.manifests[source]["files"]["deployment-catalog.json"][
                "sha256"
            ],
        )
        require(
            body == preflight.canonical(context.catalogs[source])
            or json.loads(body) == context.catalogs[source],
            "CATALOG_CHANGED",
        )
        command += ["--catalog", str(catalog)]
    # This temporary controller snapshot is not a runtime/node artifact. It is
    # removed before any authoritative target receipt observation is requested.
    with tempfile.TemporaryDirectory(prefix="drp-assembly-placement-") as directory:
        snapshot = Path(directory) / "inventory.json"
        with snapshot.open("xb") as stream:
            os.chmod(snapshot, 0o600)
            stream.write(preflight.canonical(inventory) + b"\n")
        command.insert(6, str(snapshot))
        try:
            result = subprocess.run(
                command,
                env=preflight.environment(),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AssemblyError(
                "PLATFORM_ASSEMBLY_PLACEMENT_VALIDATOR_FAILED"
            ) from None
    try:
        response = mapping(json.loads(result.stdout), "PLACEMENT_VALIDATOR_FAILED")
    except ValueError:
        raise AssemblyError("PLATFORM_ASSEMBLY_PLACEMENT_VALIDATOR_FAILED") from None
    if result.returncode:
        code = response.get("code", "")
        if isinstance(code, str) and re.fullmatch(r"PLACEMENT_[A-Z_]+", code):
            raise AssemblyError("PLATFORM_ASSEMBLY_" + code)
        raise AssemblyError("PLATFORM_ASSEMBLY_PLACEMENT_VALIDATOR_FAILED")
    require(
        response.get("status") == "VALIDATED_INVENTORY"
        and response.get("ready_to_start") is False,
        "PLACEMENT_VALIDATOR_FAILED",
    )
    inputs.unchanged()


def configuration(
    key: str,
    value: Any,
    *,
    node: str,
    role_name: str,
    task: bool,
    context: workflow.Context,
    original: workflow.Context,
    inputs: Inputs,
    input_root: Path,
    output: Path,
    nodes: dict[str, Any],
    resolve_images: bool = True,
    planned_tools: dict[str, Any] | None = None,
) -> Configuration:
    row = mapping(value, "CONFIGURATION_INVALID")
    if "native_operation" in row:
        require(
            task and set(row) == NATIVE_TASK_FIELDS and role_name == fencing.ROLE,
            "NATIVE_TASK_INVALID",
        )
        roles = role_index(context)
        require(
            node in nodes
            and role_name in roles
            and roles[role_name][0] == "infrastructure"
            and roles[role_name][1]["owner"] == "postgresql"
            and roles[role_name][1]["kind"] == "operation",
            "ROLE_OR_NODE_UNKNOWN",
        )
        native_image = immutable(row["image"])
        template = {
            "recipes": copy.deepcopy(row["recipes"]),
            "native_operation": copy.deepcopy(row["native_operation"]),
            "configuration_sha256": None,
        }
        result = fencing.contract(
            context,
            {"action": "task", "role": role_name, "node": node, "image": native_image},
            template,
        )
        native = result["native"]
        for reference in [native["binding"], *result["private_inputs"].values()]:
            inputs.pinned(reference, root=input_root)
        binding_envelope = fencing.object_file(native["binding"])
        for name, checksum in binding_envelope["inputs"].items():
            inputs.pinned({"path": name, "sha256": checksum}, root=input_root)
        source_archive = native["source_archive"]
        inputs.read(
            absolute(source_archive["path"]),
            private=False,
            limit=256 * MIB,
            expected=source_archive["sha256"],
        )
        return Configuration(
            key,
            node,
            role_name,
            "infrastructure",
            "postgresql",
            "config:assembly.task." + key,
            template,
            b"",
            {},
            native_image,
        )
    expected = TASK_FIELDS if task else INSTANCE_FIELDS
    require(
        set(row) - (set() if task else {"native_lifecycle"}) == expected,
        "CONFIGURATION_INVALID",
    )
    roles = role_index(context)
    require(node in nodes and role_name in roles, "ROLE_OR_NODE_UNKNOWN")
    source, role = roles[role_name]
    require(role["kind"] == ("operation" if task else "runtime"), "ROLE_KIND_INVALID")
    require(role_name != fencing.ROLE, "NATIVE_TASK_REQUIRED")
    project = row["project"]
    require(
        isinstance(project, str)
        and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project) is not None,
        "PROJECT_INVALID",
    )
    workspace = absolute(row["workspace"])
    require(
        workspace.parent == absolute(nodes[node]["artifact_root"]),
        "WORKSPACE_PARENT_INVALID",
    )
    require(
        not overlaps(workspace, input_root) and not overlaps(workspace, output),
        "WORKSPACE_SCOPE_CONFLICT",
    )
    for path in nodes[node]["source_roots"].values():
        require(not overlaps(workspace, absolute(path)), "WORKSPACE_SCOPE_CONFLICT")
    recipes = row["recipes"]
    require(
        isinstance(recipes, list)
        and bool(recipes)
        and all(isinstance(p, str) and p in role["recipes"] for p in recipes)
        and len(recipes) == len(set(recipes)),
        "RECIPE_INVALID",
    )
    texts = []
    for name in recipes:
        require(name in context.manifests[source]["files"], "RECIPE_INVALID")
        expected_hash = context.manifests[source]["files"][name]["sha256"]
        texts.append(
            inputs.read(
                context.roots[source] / name,
                limit=4 * MIB,
                private=False,
                expected=expected_hash,
            ).decode("utf-8")
        )
    _, raw = inputs.pinned(row["environment_file"], root=input_root)
    values = environment(raw)
    aliases = mapping(row["image_bindings"], "IMAGE_BINDINGS_INVALID")
    for name, reference in aliases.items():
        require(
            ENVIRONMENT_KEY.fullmatch(name) is not None
            and name.endswith("_IMAGE")
            and name in role.get("configuration_variables", [])
            and not SECRET_NAME.search(name),
            "IMAGE_ENV_KEY_INVALID",
        )
        if resolve_images:
            values[name] = image_alias(
                reference,
                target_node=node,
                target_role=role_name,
                context=context,
                original=original,
                task=task,
            )
        else:
            alias_scope(
                reference,
                node=node,
                role_name=role_name,
                context=context,
                tools=planned_tools or {},
                task=task,
            )
    for name, operator in REQUIRED_VARIABLE.findall("\n".join(texts)):
        require(
            (not resolve_images and name in aliases)
            or (name in values and (operator != ":?" or bool(values[name]))),
            "REQUIRED_ENV_INPUT_MISSING",
        )
    projects = [v for k, v in values.items() if k.endswith("_COMPOSE_PROJECT")]
    require(not projects or projects == [project], "PROJECT_ENV_MISMATCH")
    body = "".join(k + "=" + v + "\n" for k, v in sorted(values.items())).encode()
    require(0 < len(body) <= MIB, "ENV_SIZE_INVALID")
    files = mapping(row["private_files"], "PRIVATE_FILES_INVALID")
    require(len(files) <= 127, "PRIVATE_FILES_INVALID")
    for destination, item in files.items():
        name = PurePosixPath(destination)
        require(
            destination == str(name)
            and not name.is_absolute()
            and ".." not in name.parts
            and len(name.parts) > 1
            and name.parts[0] == "secrets",
            "PRIVATE_DESTINATION_INVALID",
        )
        record = mapping(item, "PRIVATE_FILES_INVALID")
        require(
            set(record) == {"source", "sha256", "mode"}
            and type(record["mode"]) is int
            and record["mode"] in {0o600, 0o640},
            "PRIVATE_FILES_INVALID",
        )
        inputs.pinned(
            {"path": record["source"], "sha256": record["sha256"]}, root=input_root
        )
    workflow.private_source_files({"private_files": files})
    reference = "config:assembly." + ("task." if task else "instance.") + key
    template = {
        "recipes": recipes,
        "project_directory": str(workspace),
        "project": project,
        "env_file": str(workspace / ".env"),
        "inputs": {str(workspace / ".env"): hashlib.sha256(body).hexdigest()},
        "configuration_sha256": None,
    }
    if "native_lifecycle" in row:
        template["native_lifecycle"] = copy.deepcopy(row["native_lifecycle"])
    image = None
    if task:
        if isinstance(row["image"], str):
            image = immutable(row["image"])
        elif resolve_images:
            image = image_alias(
                row["image"],
                target_node=node,
                target_role=role_name,
                context=context,
                original=original,
                task=True,
            )
        else:
            alias_scope(
                row["image"],
                node=node,
                role_name=role_name,
                context=context,
                tools=planned_tools or {},
                task=True,
            )
    return Configuration(
        key,
        node,
        role_name,
        source,
        role["owner"],
        reference,
        template,
        body,
        files,
        image,
    )


def precheck_inputs(
    arguments: Arguments,
    inputs: Inputs,
    spec: dict[str, Any],
    context: workflow.Context,
    build_plan: workflow.Plan | None,
) -> None:
    """Reject missing/unsafe owner inputs and alias scope before node observations."""
    require(
        spec["mode"] != "deployment" or build_plan is None,
        "DEPLOYMENT_BUILD_ADMISSION_REQUIRED",
    )
    require(
        spec["mode"] != "deployment"
        or all(
            row["admission_status"] == "RELEASE_ADMITTED"
            for row in context.lock["sources"]
        ),
        "SOURCE_ADMISSION_REQUIRED",
    )
    input_root = absolute(spec["input_root"])
    nodes = mapping(spec["nodes"], "NODES_INVALID")
    bindings = mapping(spec["bindings"], "BINDINGS_INVALID")
    paths = {
        name: str(inputs.pinned(row, limit=4 * MIB)[0])
        for name, row in bindings.items()
    }
    workflow.node_bindings(context, {"nodes": nodes, "bindings": paths})
    validate_output(arguments.output, input_root, context, nodes)
    for root in context.roots.values():
        require(not overlaps(input_root, root), "OWNER_INPUT_SOURCE_CONFLICT")
    instances = {r["id"]: r for r in context.inventory["instances"]}
    required_roles = {
        name
        for name, (_, row) in role_index(context).items()
        if row["kind"] == "runtime"
    }
    require(
        required_roles <= {r["role"] for r in instances.values()},
        "CATALOG_COVERAGE_INCOMPLETE",
    )
    selected = mapping(spec["instances"], "INSTANCES_INVALID")
    require(set(selected) == set(instances), "INSTANCE_COVERAGE_INCOMPLETE")
    tasks = mapping(spec["tasks"], "TASKS_INVALID")
    barriers = mapping(spec["barriers"], "BARRIERS_INVALID")
    tools = (
        {r["id"]: r for r in build_plan.steps if r.get("kind") == "tool"}
        if build_plan
        else {}
    )
    configurations: list[Configuration] = []
    graph: dict[str, list[str]] = {}
    runtime_projects: set[tuple[str, str]] = set()
    for name, instance in instances.items():
        row = mapping(selected[name], "INSTANCE_INVALID")
        config = configuration(
            name,
            row,
            node=instance["node"],
            role_name=instance["role"],
            task=False,
            context=context,
            original=context,
            inputs=inputs,
            input_root=input_root,
            output=arguments.output,
            nodes=nodes,
            resolve_images=False,
            planned_tools=tools,
        )
        slot = (config.node, config.template["project"])
        require(slot not in runtime_projects, "RUNTIME_PROJECT_REUSED")
        runtime_projects.add(slot)
        configurations.append(config)
        projected = {**instance, "endpoints": row["endpoints"]}
        for field in ("credentials", "state", "endpoints"):
            require(isinstance(row[field], list), "INSTANCE_BINDINGS_INVALID")
        check_gate(
            inputs, row["gate"], projected, context.inventory["mode"], input_root
        )
        graph[start_step_id(name)] = dependencies(row["needs"])
    for name, value in tasks.items():
        identifier(name)
        require(name not in graph, "STEP_ID_COLLISION")
        row = mapping(value, "TASK_INVALID")
        config = configuration(
            name,
            row,
            node=row["node"],
            role_name=row["role"],
            task=True,
            context=context,
            original=context,
            inputs=inputs,
            input_root=input_root,
            output=arguments.output,
            nodes=nodes,
            resolve_images=False,
            planned_tools=tools,
        )
        configurations.append(config)
        graph[name] = dependencies(row["needs"])
    slots: list[tuple[str, Path]] = []
    for config in configurations:
        if "native_operation" in config.template:
            continue
        workspace = absolute(config.template["project_directory"])
        require(
            not any(
                node == config.node and overlaps(workspace, other)
                for node, other in slots
            ),
            "WORKSPACE_REUSED",
        )
        slots.append((config.node, workspace))
    bootstraps = mapping(spec["bootstraps"], "BOOTSTRAPS_INVALID")
    inventory_nodes = {n["id"]: n for n in context.inventory["nodes"]}
    require(
        set(bootstraps)
        == {n["identity"]["configuration_ref"] for n in inventory_nodes.values()},
        "BOOTSTRAP_COVERAGE_INCOMPLETE",
    )
    for node_id, node in inventory_nodes.items():
        row = mapping(
            bootstraps[node["identity"]["configuration_ref"]], "BOOTSTRAP_INVALID"
        )
        require(set(row) == {"path", "sha256", "needs"}, "BOOTSTRAP_INVALID")
        inputs.pinned(
            {k: row[k] for k in ("path", "sha256")}, root=input_root, limit=4 * MIB
        )
        name = bootstrap_step_id(node_id)
        require(name not in graph, "STEP_ID_COLLISION")
        needs = dependencies(row["needs"])
        require(bool(needs), "BOOTSTRAP_READINESS_DEPENDENCY_REQUIRED")
        server = node["identity"]["server_endpoint"].partition(":")[0]
        require(
            server in instances
            and instances[server]["role"] == "platform-infrastructure/spire-server",
            "BOOTSTRAP_SERVER_INVALID",
        )
        if start_step_id(server) not in needs:
            needs.append(start_step_id(server))
        graph[name] = needs
        for identity, instance in instances.items():
            if (
                instance["node"] == node_id
                and instance["role"] != "platform-infrastructure/spire-server"
            ):
                if name not in graph[start_step_id(identity)]:
                    graph[start_step_id(identity)].append(name)
    awaited: set[str] = set()
    for name, value in barriers.items():
        identifier(name)
        require(name not in graph, "STEP_ID_COLLISION")
        row = mapping(value, "BARRIER_INVALID")
        require(set(row) == {"instances", "needs"}, "BARRIER_INVALID")
        members = dependencies(row["instances"])
        require(
            bool(members)
            and set(members) <= set(instances)
            and not awaited.intersection(members),
            "BARRIER_COVERAGE_INVALID",
        )
        awaited.update(members)
        needs = dependencies(row["needs"])
        graph[name] = list(
            dict.fromkeys([*needs, *(start_step_id(m) for m in members)])
        )
    require(awaited == set(instances), "BARRIER_COVERAGE_INCOMPLETE")
    require(
        all(name in graph for needs in graph.values() for name in needs),
        "DEPENDENCY_MISSING",
    )
    from graphlib import CycleError, TopologicalSorter

    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError:
        raise AssemblyError("PLATFORM_ASSEMBLY_DEPENDENCY_CYCLE") from None
    ancestors: dict[str, set[str]] = {}
    for name in order:
        ancestors[name] = set(graph[name])
        for predecessor in graph[name]:
            ancestors[name].update(ancestors[predecessor])
    if any("native_operation" in c.template for c in configurations):
        by_key = {c.key: c for c in configurations if c.key in tasks}
        definitions: dict[str, Any] = {}
        projected_steps: dict[str, dict[str, Any]] = {}
        for name, needs in graph.items():
            if name in by_key:
                config = by_key[name]
                definitions[config.reference] = config.template
                projected_steps[name] = {
                    "id": name,
                    "action": "task",
                    "node": config.node,
                    "role": config.role,
                    "image": config.task_image,
                    "configuration_ref": config.reference,
                    "needs": needs,
                }
            elif name in barriers:
                projected_steps[name] = {
                    "id": name,
                    "action": "await",
                    "instances": barriers[name]["instances"],
                    "needs": needs,
                }
            else:
                instance = next(
                    (r for r in instances.values() if start_step_id(r["id"]) == name),
                    None,
                )
                projected_steps[name] = {
                    "id": name,
                    "action": "start" if instance else "bootstrap",
                    **({"instance": instance["id"]} if instance else {}),
                    "needs": needs,
                }
        fencing.groups(context, [projected_steps[n] for n in order], definitions)
    for node_id, node in inventory_nodes.items():
        server = node["identity"]["server_endpoint"].partition(":")[0]
        server_barriers = {
            name for name, row in barriers.items() if server in row["instances"]
        }
        require(
            bool(server_barriers & ancestors[bootstrap_step_id(node_id)]),
            "BOOTSTRAP_READINESS_DEPENDENCY_REQUIRED",
        )
    require(isinstance(spec["connections"], list), "CONNECTIONS_INVALID")
    projected_inventory = copy.deepcopy(context.inventory)
    projected_inventory["connections"] = copy.deepcopy(spec["connections"])
    for instance in projected_inventory["instances"]:
        for field in ("credentials", "state", "endpoints"):
            instance[field] = copy.deepcopy(selected[instance["id"]][field])
    for node in projected_inventory["nodes"]:
        node["identity"]["configuration_sha256"] = (
            "sha256:" + bootstraps[node["identity"]["configuration_ref"]]["sha256"]
        )
    check_placement(context, projected_inventory, inputs)
    inputs.unchanged()


def prepare(arguments: Arguments, inputs: Inputs) -> Prepared:
    spec = read_json(inputs, arguments.assembly)
    require(
        set(spec) == TOP_FIELDS
        and type(spec["schema_version"]) is int
        and spec["schema_version"] == 1
        and spec["mode"] in {"qualification", "deployment"},
        "SPEC_INVALID",
    )
    require(
        isinstance(spec["deployment_id"], str)
        and str(uuid.UUID(spec["deployment_id"])) == spec["deployment_id"],
        "DEPLOYMENT_ID_INVALID",
    )
    input_root = absolute(spec["input_root"])
    validate_root(input_root)
    original, context, build_plan = control_context(arguments, inputs, spec)
    require(
        spec["mode"] != "deployment" or context.build_preparation is None,
        "DEPLOYMENT_BUILD_ADMISSION_REQUIRED",
    )
    require(
        spec["mode"] != "deployment"
        or all(
            row["admission_status"] == "RELEASE_ADMITTED"
            for row in context.lock["sources"]
        ),
        "SOURCE_ADMISSION_REQUIRED",
    )
    require(
        selected_context_identity(original) == selected_context_identity(context),
        "BUILD_SOURCE_BINDING_CHANGED",
    )
    nodes = mapping(spec["nodes"], "NODES_INVALID")
    bindings = mapping(spec["bindings"], "BINDINGS_INVALID")
    binding_paths = {
        reference: str(inputs.pinned(row, limit=4 * MIB)[0])
        for reference, row in bindings.items()
    }
    validated_bindings = workflow.node_bindings(
        context, {"nodes": nodes, "bindings": binding_paths}
    )
    if context.build_preparation is not None:
        require(
            context.build_preparation["bindings"] == validated_bindings
            and context.build_preparation["node_environments"]
            == {name: row["environment"] for name, row in nodes.items()},
            "BUILD_EXECUTOR_CHANGED",
        )
    validate_output(arguments.output, input_root, context, nodes)
    for root in context.roots.values():
        require(not overlaps(input_root, root), "OWNER_INPUT_SOURCE_CONFLICT")
    instances = {r["id"]: r for r in original.inventory["instances"]}
    require(
        len(instances) == len(original.inventory["instances"]), "INSTANCE_DUPLICATE"
    )
    selected = mapping(spec["instances"], "INSTANCES_INVALID")
    require(set(selected) == set(instances), "INSTANCE_COVERAGE_INCOMPLETE")
    roles = role_index(context)
    required_roles = {
        name for name, (_, row) in roles.items() if row["kind"] == "runtime"
    }
    require(
        required_roles <= {r["role"] for r in instances.values()},
        "CATALOG_COVERAGE_INCOMPLETE",
    )
    tasks = mapping(spec["tasks"], "TASKS_INVALID")
    require(len(tasks) <= 10000, "TASKS_INVALID")
    for name in tasks:
        identifier(name)
    barriers = mapping(spec["barriers"], "BARRIERS_INVALID")
    require(bool(barriers), "BARRIERS_REQUIRED")
    inventory = copy.deepcopy(original.inventory)
    final_instances = {r["id"]: r for r in inventory["instances"]}
    configurations: list[Configuration] = []
    steps: list[dict[str, Any]] = []
    runtime_slots: set[tuple[str, str]] = set()
    workspace_slots: list[tuple[str, Path]] = []
    for name, instance in sorted(instances.items()):
        identifier(name)
        row = mapping(selected[name], "INSTANCE_INVALID")
        config = configuration(
            name,
            row,
            node=instance["node"],
            role_name=instance["role"],
            task=False,
            context=context,
            original=original,
            inputs=inputs,
            input_root=input_root,
            output=arguments.output,
            nodes=nodes,
        )
        slot = (config.node, config.template["project"])
        require(slot not in runtime_slots, "RUNTIME_PROJECT_REUSED")
        runtime_slots.add(slot)
        configurations.append(config)
        for field in ("credentials", "state", "endpoints"):
            require(isinstance(row[field], list), "INSTANCE_BINDINGS_INVALID")
            final_instances[name][field] = copy.deepcopy(row[field])
        check_gate(
            inputs, row["gate"], final_instances[name], inventory["mode"], input_root
        )
        steps.append(
            {
                "id": start_step_id(name),
                "action": "start",
                "instance": name,
                "needs": dependencies(row["needs"]),
            }
        )
    for name, item in sorted(tasks.items()):
        row = mapping(item, "TASK_INVALID")
        config = configuration(
            name,
            row,
            node=row["node"],
            role_name=row["role"],
            task=True,
            context=context,
            original=original,
            inputs=inputs,
            input_root=input_root,
            output=arguments.output,
            nodes=nodes,
        )
        configurations.append(config)
        steps.append(
            {
                "id": name,
                "action": "task",
                "node": config.node,
                "role": config.role,
                "image": config.task_image,
                "configuration_ref": config.reference,
                "configuration_sha256": "",
                "needs": dependencies(row["needs"]),
            }
        )
    for config in configurations:
        if "native_operation" in config.template:
            continue
        workspace = absolute(config.template["project_directory"])
        require(
            not any(
                node == config.node and overlaps(workspace, other)
                for node, other in workspace_slots
            ),
            "WORKSPACE_REUSED",
        )
        workspace_slots.append((config.node, workspace))
    bootstraps = mapping(spec["bootstraps"], "BOOTSTRAPS_INVALID")
    inventory_nodes = {row["id"]: row for row in inventory["nodes"]}
    require(
        set(bootstraps)
        == {n["identity"]["configuration_ref"] for n in inventory_nodes.values()},
        "BOOTSTRAP_COVERAGE_INCOMPLETE",
    )
    bootstrap_paths: dict[str, str] = {}
    for node_id, node in sorted(inventory_nodes.items()):
        reference = node["identity"]["configuration_ref"]
        row = mapping(bootstraps[reference], "BOOTSTRAP_INVALID")
        require(set(row) == {"path", "sha256", "needs"}, "BOOTSTRAP_INVALID")
        path, _ = inputs.pinned(
            {k: row[k] for k in ("path", "sha256")}, root=input_root, limit=4 * MIB
        )
        bootstrap_paths[reference] = str(path)
        node["identity"]["configuration_sha256"] = "sha256:" + row["sha256"]
        server_id = node["identity"]["server_endpoint"].partition(":")[0]
        require(
            server_id in instances
            and instances[server_id]["role"] == "platform-infrastructure/spire-server",
            "BOOTSTRAP_SERVER_INVALID",
        )
        needs = dependencies(row["needs"])
        require(bool(needs), "BOOTSTRAP_READINESS_DEPENDENCY_REQUIRED")
        server_step = start_step_id(server_id)
        if server_step not in needs:
            needs.append(server_step)
        steps.append(
            {
                "id": bootstrap_step_id(node_id),
                "action": "bootstrap",
                "node": node_id,
                "needs": needs,
            }
        )
        for step in steps:
            if step["action"] == "start":
                instance = instances[step["instance"]]
                if (
                    instance["node"] == node_id
                    and instance["role"] != "platform-infrastructure/spire-server"
                ):
                    bootstrap_step = bootstrap_step_id(node_id)
                    if bootstrap_step not in step["needs"]:
                        step["needs"].append(bootstrap_step)
    awaited: set[str] = set()
    for name, value in sorted(barriers.items()):
        identifier(name)
        row = mapping(value, "BARRIER_INVALID")
        require(set(row) == {"instances", "needs"}, "BARRIER_INVALID")
        members = dependencies(row["instances"])
        require(
            bool(members)
            and set(members) <= set(instances)
            and not awaited.intersection(members),
            "BARRIER_COVERAGE_INVALID",
        )
        awaited.update(members)
        needs = dependencies(row["needs"])
        for member in members:
            predecessor = start_step_id(member)
            if predecessor not in needs:
                needs.append(predecessor)
        steps.append(
            {"id": name, "action": "await", "instances": members, "needs": needs}
        )
    require(awaited == set(instances), "BARRIER_COVERAGE_INCOMPLETE")
    registry = {step["id"]: step for step in steps}
    require(len(registry) == len(steps), "STEP_ID_COLLISION")
    require(
        all(name in registry for step in steps for name in step["needs"]),
        "DEPENDENCY_MISSING",
    )
    from graphlib import CycleError, TopologicalSorter

    try:
        tuple(
            TopologicalSorter(
                {name: row["needs"] for name, row in registry.items()}
            ).static_order()
        )
    except CycleError:
        raise AssemblyError("PLATFORM_ASSEMBLY_DEPENDENCY_CYCLE") from None
    require(isinstance(spec["connections"], list), "CONNECTIONS_INVALID")
    inventory["connections"] = copy.deepcopy(spec["connections"])
    inputs.unchanged()
    return Prepared(
        original,
        context,
        spec,
        tuple(configurations),
        inventory,
        tuple(steps),
        binding_paths,
        bootstrap_paths,
        build_plan,
    )


def rendered(
    prepared: Prepared, output: Path
) -> tuple[dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """Render immutable bytes without writing to source/node directories."""
    files: dict[str, bytes] = {}
    inventory = copy.deepcopy(prepared.inventory)
    by_instance = {row["id"]: row for row in inventory["instances"]}
    steps = copy.deepcopy(list(prepared.steps))
    tasks = {row["id"]: row for row in steps if row["action"] == "task"}
    configurations: dict[str, str] = {}
    preparations: dict[str, Any] = {}
    for config in prepared.configurations:
        kind = "task" if config.task_image is not None else "instance"
        base = kind + "-" + config.key
        env_name, template_name = base + ".env", base + ".json"
        template_body = preflight.canonical(config.template) + b"\n"
        checksum = "sha256:" + hashlib.sha256(template_body).hexdigest()
        native = "native_operation" in config.template
        if not native:
            files[env_name] = config.environment
        files[template_name] = template_body
        configurations[config.reference] = str(output / template_name)
        if not native:
            preparations[config.reference] = {
                "node": config.node,
                "role": config.role,
                "environment_file": str(output / env_name),
                "private_files": copy.deepcopy(config.private_files),
            }
        if config.task_image is None:
            by_instance[config.key]["configuration_ref"] = config.reference
            by_instance[config.key]["configuration_sha256"] = checksum
        else:
            tasks[config.key]["configuration_sha256"] = checksum
    spec = prepared.spec
    document = {
        "schema_version": 1,
        "mode": spec["mode"],
        "deployment_id": spec["deployment_id"],
        "bindings": dict(prepared.binding_paths),
        "nodes": copy.deepcopy(spec["nodes"]),
        "configurations": configurations,
        "preparations": preparations,
        "bootstraps": dict(prepared.bootstrap_paths),
        "gates": {
            name: copy.deepcopy(row["gate"]) for name, row in spec["instances"].items()
        },
        "steps": steps,
    }
    files["inventory.json"] = preflight.canonical(inventory) + b"\n"
    files["workflow.json"] = preflight.canonical(document) + b"\n"
    require(
        len(files)
        == 2
        + sum(
            1 if "native_operation" in c.template else 2
            for c in prepared.configurations
        ),
        "OUTPUT_FILENAME_COLLISION",
    )
    return files, inventory, document


def assert_sources(
    context: workflow.Context, arguments: Arguments, fingerprint: str
) -> None:
    require(
        workflow.digest(selected_context_identity(context)) == fingerprint,
        "SOURCE_BINDING_CHANGED",
    )
    index = preflight.read(arguments.sources)
    for pin in context.lock["sources"]:
        root, _ = preflight.verify_source(pin, index[pin["id"]])
        require(root == context.roots[pin["id"]], "SOURCE_BINDING_CHANGED")


def invocation(arguments: Arguments, output: Path) -> list[str]:
    command = [
        sys.executable,
        str(Path(__file__).with_name("platform_workflow.py")),
        "plan",
        "--lock",
        str(arguments.lock),
        "--sources",
        str(arguments.sources),
        "--inventory",
        str(output / "inventory.json"),
        "--cosign",
        str(arguments.cosign),
        "--workflow",
        str(output / "workflow.json"),
    ]
    if arguments.build_plan is not None:
        command += [
            "--build-plan",
            str(arguments.build_plan),
            "--build-result",
            str(arguments.build_result),
            "--build-state",
            str(arguments.build_state),
            "--build-inventory",
            str(arguments.build_inventory or arguments.inventory),
        ]
    return command


def assemble(arguments: Arguments) -> dict[str, Any]:
    inputs = Inputs()
    output = Output(absolute(str(arguments.output)))
    published = False
    try:
        prepared = prepare(arguments, inputs)
        source_fingerprint = workflow.digest(
            selected_context_identity(prepared.original)
        )
        files, _, _ = rendered(prepared, output.root)
        inputs.unchanged()
        output.directory(output.root)
        for name, body in files.items():
            output.write(name, body)
        final = workflow.load_context(
            arguments.lock,
            arguments.sources,
            output.root / "inventory.json",
            arguments.cosign,
        )
        require(
            workflow.digest(selected_context_identity(final)) == source_fingerprint,
            "SOURCE_BINDING_CHANGED",
        )
        if prepared.build_plan is not None:
            final = build.bind_results(
                prepared.build_plan,
                cast(Path, arguments.build_result),
                cast(Path, arguments.build_state),
                startup_context=final,
            )
        plan = workflow.compile_plan(final, output.root / "workflow.json")
        inputs.unchanged()
        assert_sources(final, arguments, source_fingerprint)
        # The existing compiler must not rewrite any generated input.
        for name, expected in files.items():
            path = output.root / name
            output.owned(path)
            require(
                path.is_file()
                and not path.is_symlink()
                and path.read_bytes() == expected,
                "OUTPUT_CHANGED",
            )
        receipt = {
            "schema_version": 1,
            "status": "PLATFORM_ASSEMBLY_BUNDLE_PREPARED",
            "mode": prepared.spec["mode"],
            "deployment_id": prepared.spec["deployment_id"],
            "plan_sha256": plan.sha256,
            "input_sha256": inputs.fingerprint(),
            "files": {
                name: hashlib.sha256(body).hexdigest()
                for name, body in sorted(files.items())
            },
            "runtime_instances": len(prepared.inventory["instances"]),
            "operation_tasks": sum(s["action"] == "task" for s in plan.steps),
            "bootstrap_steps": sum(s["action"] == "bootstrap" for s in plan.steps),
            "readiness_barriers": sum(s["action"] == "await" for s in plan.steps),
            "workflow_plan_command": invocation(arguments, output.root),
            "root_preflight_exercised": True,
            "target_receipt_observation_requested": prepared.build_plan is not None,
            "metadata_files_created": True,
            "node_runtime_effects_requested": False,
            "ready_to_start": False,
            "image_admission_verified": False,
            "owner_quality_admission_verified": False,
            "full_platform_e2e_verified": False,
            "physical_distribution_verified": False,
            "queue_resume_issued": False,
            "inference_requested": False,
        }
        output.json("assembly-receipt.json", receipt)
        output.finish()
        published = True
        return {
            key: receipt[key]
            for key in (
                "status",
                "mode",
                "plan_sha256",
                "runtime_instances",
                "operation_tasks",
                "bootstrap_steps",
                "readiness_barriers",
                "root_preflight_exercised",
                "target_receipt_observation_requested",
                "node_runtime_effects_requested",
                "ready_to_start",
                "image_admission_verified",
                "owner_quality_admission_verified",
                "full_platform_e2e_verified",
                "physical_distribution_verified",
                "queue_resume_issued",
                "inference_requested",
            )
        }
    finally:
        if not published:
            output.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lock", type=Path, default=preflight.ROOT / "dependencies/platform.lock.json"
    )
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--cosign", type=Path, required=True)
    parser.add_argument("--assembly", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-plan", type=Path)
    parser.add_argument("--build-result", type=Path)
    parser.add_argument("--build-state", type=Path)
    parser.add_argument("--build-inventory", type=Path)
    value = parser.parse_args()
    try:
        require(sys.version_info[:2] == (3, 13), "PYTHON_313_REQUIRED")
        result = assemble(Arguments(**vars(value)))
    except (ValueError, OSError, KeyError, TypeError) as error:
        code = str(error)
        if re.fullmatch(r"PLATFORM_[A-Z0-9_]+", code) is None:
            code = "PLATFORM_ASSEMBLY_INPUT_INVALID"
        print(json.dumps({"status": "BLOCKED", "code": code}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
