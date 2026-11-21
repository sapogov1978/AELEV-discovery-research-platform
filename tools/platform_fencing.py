"""Fixed PostgreSQL node bootstrap adapter; existing SDK owns all node effects."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
from typing import Any, Callable, cast
import uuid

import platform_preflight as preflight

ROLE = "platform-infrastructure/postgresql-fencing-node-install"
RECIPE = "postgresql/fencing-node-installation.json"
PROCEDURE = "postgresql-fencing-node-install"
TEMPLATE_FIELDS = {"recipes", "native_operation", "configuration_sha256"}
NATIVE_FIELDS = {
    "kind",
    "sql_instance",
    "fencer_instance",
    "etcd_instances",
    "binding",
    "source_archive",
    "target",
    "node_configuration_file",
    "capability_file",
    "credentials",
    "runtime_public_keys",
}
CREDENTIALS = {"etcd-ca.crt", "etcd-client.crt", "etcd-client.key"}


class FencingError(ValueError):
    pass


def require(value: bool, code: str) -> None:
    if not value:
        raise FencingError("PLATFORM_WORKFLOW_FENCING_" + code)


def absolute(value: Any) -> Path:
    require(
        isinstance(value, str) and not any(ord(c) < 32 or ord(c) == 127 for c in value),
        "PATH_INVALID",
    )
    path = Path(value)
    require(
        path.is_absolute() and ".." not in path.parts and str(path) == value,
        "PATH_INVALID",
    )
    return path


def pinned(
    value: Any, *, public: bool = False, limit: int = 65536
) -> tuple[Path, bytes]:
    require(
        isinstance(value, dict) and set(value) == {"path", "sha256"}, "FILE_INVALID"
    )
    path = absolute(value["path"])
    require(not any(p.is_symlink() for p in [path, *path.parents]), "LINK_REFUSED")
    before = path.lstat()
    require(
        stat.S_ISREG(before.st_mode)
        and before.st_nlink == 1
        and 0 < before.st_size <= limit,
        "FILE_INVALID",
    )
    require(
        public
        or (before.st_uid == os.getuid() and stat.S_IMODE(before.st_mode) == 0o600),
        "PRIVATE_INPUT_REQUIRED",
    )
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        body = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    fields = (
        "st_dev",
        "st_ino",
        "st_uid",
        "st_gid",
        "st_mode",
        "st_nlink",
        "st_size",
        "st_mtime_ns",
        "st_ctime_ns",
    )
    require(
        all(
            getattr(before, k) == getattr(opened, k) == getattr(after, k)
            for k in fields
        )
        and len(body) == before.st_size,
        "INPUT_CHANGED",
    )
    require(
        isinstance(value["sha256"], str)
        and re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) is not None
        and hashlib.sha256(body).hexdigest() == value["sha256"],
        "INPUT_CHANGED",
    )
    return path, body


def object_file(value: Any) -> dict[str, Any]:
    _, body = pinned(value)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in items:
            require(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = item
        return result

    result = json.loads(body, object_pairs_hook=pairs)
    require(isinstance(result, dict), "OBJECT_REQUIRED")
    return cast(dict[str, Any], result)


def key_blob(encoded: str) -> bytes:
    try:
        body = base64.b64decode(encoded, validate=True)
    except ValueError:
        require(False, "PUBLIC_KEY_INVALID")
        raise AssertionError
    require(
        len(body) == 51
        and body[:19] == struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32),
        "PUBLIC_KEY_INVALID",
    )
    return body


def admin_public(body: bytes) -> bytes:
    """Read the public part of a fresh, unencrypted OpenSSH ED25519 key only."""
    lines = body.strip().splitlines()
    require(
        len(lines) >= 3
        and lines[0] == b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----"
        and lines[-1] == b"-----END " + b"OPENSSH PRIVATE KEY-----",
        "ADMIN_KEY_INVALID",
    )
    raw = base64.b64decode(b"".join(lines[1:-1]), validate=True)
    require(raw.startswith(b"openssh-key-v1\0"), "ADMIN_KEY_INVALID")
    offset = 15

    def field() -> bytes:
        nonlocal offset
        require(len(raw) >= offset + 4, "ADMIN_KEY_INVALID")
        size = struct.unpack(">I", raw[offset : offset + 4])[0]
        offset += 4
        require(size <= 65536 and len(raw) >= offset + size, "ADMIN_KEY_INVALID")
        result = raw[offset : offset + size]
        offset += size
        return result

    require(
        field() == b"none" and field() == b"none" and field() == b"",
        "ADMIN_KEY_INVALID",
    )
    require(raw[offset : offset + 4] == struct.pack(">I", 1), "ADMIN_KEY_INVALID")
    offset += 4
    public = field()
    require(public == key_blob(base64.b64encode(public).decode()), "ADMIN_KEY_INVALID")
    require(bool(field()) and offset == len(raw), "ADMIN_KEY_INVALID")
    return public


def contract(
    context: Any, step: dict[str, Any], template: dict[str, Any]
) -> dict[str, Any]:
    require(
        set(template) == TEMPLATE_FIELDS and template["recipes"] == [RECIPE],
        "TEMPLATE_INVALID",
    )
    expected = template["configuration_sha256"]
    require(
        expected is None
        or isinstance(expected, str)
        and re.fullmatch(r"[a-f0-9]{64}", expected) is not None,
        "CONFIGURATION_INVALID",
    )
    native = template["native_operation"]
    require(
        isinstance(native, dict)
        and set(native) == NATIVE_FIELDS
        and native["kind"] == PROCEDURE,
        "DEFINITION_INVALID",
    )
    require(step["action"] == "task" and step["role"] == ROLE, "ROLE_INVALID")
    source = context.roots["infrastructure"]
    manifest = context.manifests["infrastructure"]
    for name in (
        RECIPE,
        "postgresql/fencing_node_install.py",
        "postgresql/fencing-node.py",
        "tools/node_execution.py",
        "tools/node_artifact.py",
        "tools/owner_compose.py",
    ):
        require(
            name in manifest["files"]
            and preflight.sha(source / name) == manifest["files"][name]["sha256"],
            "SOURCE_CHANGED",
        )
    descriptor = preflight.read(source / RECIPE)
    require(
        type(descriptor.get("schema_version")) is int
        and descriptor
        == {
            "schema_version": 1,
            "id": PROCEDURE,
            "owner": "postgresql",
            "kind": "operation",
            "procedure": PROCEDURE,
            "entrypoint": "postgresql/fencing_node_install.py",
            "actions": ["plan", "task", "status"],
            "helper_image": step["image"],
        },
        "DESCRIPTOR_INVALID",
    )
    instances = {row["id"]: row for row in context.inventory["instances"]}
    require(
        native["sql_instance"] in instances and native["fencer_instance"] in instances,
        "INSTANCE_INVALID",
    )
    sql, fencer = (
        instances[native["sql_instance"]],
        instances[native["fencer_instance"]],
    )
    require(
        fencer["role"] == "platform-infrastructure/postgresql-fencer"
        and fencer.get("image") == step["image"]
        and sql["node"] == step["node"],
        "IMAGE_OR_PLACEMENT_CHANGED",
    )
    etcd = native["etcd_instances"]
    require(
        isinstance(etcd, list)
        and len(etcd) == len(set(etcd)) == 3
        and all(
            name in instances
            and instances[name]["role"] == "platform-infrastructure/etcd-" + str(i)
            for i, name in enumerate(etcd, 1)
        ),
        "DCS_INSTANCE_INVALID",
    )
    archive, _ = pinned(native["source_archive"], public=True, limit=256 * 1024**2)
    require(
        native["source_archive"]["sha256"] == manifest["archive_sha256"],
        "SOURCE_ARCHIVE_CHANGED",
    )
    config = object_file(native["node_configuration_file"])
    capability = object_file(native["capability_file"])
    require(
        set(config)
        == {
            "schema",
            "cluster",
            "node",
            "daemon_id",
            "image",
            "state_volume",
            "secrets_volume",
            "etcd",
            "timeout_seconds",
        }
        and type(config["schema"]) is int
        and config["schema"] == 1
        and isinstance(config["cluster"], str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", config["cluster"])
        is not None
        and isinstance(config["daemon_id"], str)
        and re.fullmatch(r"[A-Za-z0-9:_-]{8,128}", config["daemon_id"]) is not None
        and type(config["timeout_seconds"]) is int
        and 5 <= config["timeout_seconds"] <= 60,
        "NODE_CONFIGURATION_INVALID",
    )
    require(
        all(
            isinstance(config[name], str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", config[name])
            is not None
            for name in ("state_volume", "secrets_volume")
        )
        and config["state_volume"] != config["secrets_volume"],
        "NODE_CONFIGURATION_INVALID",
    )
    endpoints = config["etcd"]
    require(
        isinstance(endpoints, list)
        and len(endpoints) == 3
        and all(
            isinstance(row, dict)
            and set(row) == {"host", "port"}
            and isinstance(row["host"], str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}", row["host"])
            is not None
            and type(row["port"]) is int
            and 1 <= row["port"] <= 65535
            for row in endpoints
        )
        and len({(row["host"], row["port"]) for row in endpoints}) == 3,
        "NODE_CONFIGURATION_INVALID",
    )
    require(
        set(capability)
        == {
            "schema_version",
            "cluster",
            "node",
            "daemon_id",
            "platform",
            "installation_root",
            "ssh_user",
            "authorized_keys_file",
            "authorized_keys_sha256",
            "host_key_sha256",
        }
        and type(capability["schema_version"]) is int
        and capability["schema_version"] == 1
        and isinstance(capability["ssh_user"], str)
        and re.fullmatch(r"[a-z_][a-z0-9_-]{0,63}", capability["ssh_user"]) is not None
        and all(
            isinstance(capability[name], str)
            and re.fullmatch(r"[a-f0-9]{64}", capability[name]) is not None
            for name in ("authorized_keys_sha256", "host_key_sha256")
        ),
        "CAPABILITY_INVALID",
    )
    require(
        config.get("node") in {"postgresql-1", "postgresql-2", "postgresql-3"}
        and sql["role"] == "platform-infrastructure/" + config["node"]
        and config.get("image") == step["image"]
        and "secrets_volume" in config,
        "NODE_CONFIGURATION_INVALID",
    )
    inventory_node = next(
        row for row in context.inventory["nodes"] if row["id"] == step["node"]
    )
    require(
        all(
            capability.get(k) == config.get(k) for k in ("cluster", "node", "daemon_id")
        )
        and capability.get("platform") == inventory_node["platform"],
        "CAPABILITY_BINDING_INVALID",
    )
    target = native["target"]
    require(
        isinstance(target, dict)
        and set(target) == {"source_root", "artifact_root", "journal_root"},
        "TARGET_INVALID",
    )
    roots = [absolute(target[k]) for k in sorted(target)]
    installation = absolute(capability["installation_root"])
    authorization = absolute(capability["authorized_keys_file"])
    require(authorization.name == "authorized_keys", "CAPABILITY_INVALID")
    for i, left in enumerate(roots):
        require(
            not any(
                left.is_relative_to(right) or right.is_relative_to(left)
                for right in [*roots[i + 1 :], installation, authorization.parent]
            ),
            "TARGET_SCOPE_CONFLICT",
        )
    envelope = object_file(native["binding"])
    require(
        set(envelope) == {"schema_version", "purpose", "binding", "inputs"}
        and type(envelope["schema_version"]) is int
        and envelope["schema_version"] == 1
        and envelope["purpose"] == "postgresql-node-installer",
        "BINDING_INVALID",
    )
    binding = envelope["binding"]
    require(
        isinstance(binding, dict)
        and set(binding)
        == {
            "kind",
            "host",
            "user",
            "port",
            "identity_file",
            "known_hosts_file",
            "evidence_root",
        }
        and binding["kind"] == "ssh"
        and binding["user"] == capability["ssh_user"]
        and isinstance(binding["host"], str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}", binding["host"])
        is not None
        and type(binding["port"]) is int
        and 1 <= binding["port"] <= 65535,
        "BINDING_INVALID",
    )
    absolute(binding["evidence_root"])
    require(
        isinstance(envelope["inputs"], dict)
        and set(envelope["inputs"])
        == {binding["identity_file"], binding["known_hosts_file"]},
        "BINDING_INPUTS_INVALID",
    )
    admin = pinned(
        {
            "path": binding["identity_file"],
            "sha256": envelope["inputs"][binding["identity_file"]],
        }
    )[1]
    hosts = pinned(
        {
            "path": binding["known_hosts_file"],
            "sha256": envelope["inputs"][binding["known_hosts_file"]],
        }
    )[1]
    host_text = hosts.decode("ascii").strip()
    require("\n" not in host_text and "\r" not in host_text, "HOST_KEY_INVALID")
    fields = host_text.split()
    host = (
        binding["host"]
        if binding["port"] == 22
        else "[" + binding["host"] + "]:" + str(binding["port"])
    )
    require(
        len(fields) == 3 and fields[:2] == [host, "ssh-ed25519"], "HOST_KEY_INVALID"
    )
    require(
        hashlib.sha256(key_blob(fields[2])).hexdigest()
        == capability["host_key_sha256"],
        "HOST_KEY_CHANGED",
    )
    credentials = native["credentials"]
    require(
        isinstance(credentials, dict) and set(credentials) == CREDENTIALS,
        "CREDENTIALS_INVALID",
    )
    keys = native["runtime_public_keys"]
    require(isinstance(keys, list) and 1 <= len(keys) <= 16, "PUBLIC_KEYS_INVALID")
    private_inputs = {
        "node.json": native["node_configuration_file"],
        "capability.json": native["capability_file"],
        **credentials,
        **{"runtime-" + str(i) + ".pub": row for i, row in enumerate(keys)},
    }
    paths = [pinned(row)[0] for row in private_inputs.values()]
    require(len(set(paths)) == len(paths), "INPUT_SET_INVALID")
    key_values = []
    for row in keys:
        key_text = pinned(row)[1].decode("ascii").strip()
        require("\n" not in key_text and "\r" not in key_text, "PUBLIC_KEYS_INVALID")
        words = key_text.split()
        require(
            len(words) in {2, 3} and words[0] == "ssh-ed25519", "PUBLIC_KEYS_INVALID"
        )
        key_values.append(key_blob(words[1]))
    require(
        len(set(key_values)) == len(key_values)
        and admin_public(admin) not in key_values,
        "IDENTITIES_NOT_SEPARATE",
    )
    return {
        "native": native,
        "binding": binding,
        "config": config,
        "capability": capability,
        "private_inputs": private_inputs,
        "archive": str(archive),
    }


def groups(
    context: Any, steps: list[dict[str, Any]], templates: dict[str, Any]
) -> None:
    """Check the whole new DAG, without altering any legacy workflow."""
    ancestors: dict[str, set[str]] = {}
    for step in steps:
        ancestors[step["id"]] = set(step["needs"])
        for name in step["needs"]:
            ancestors[step["id"]].update(ancestors[name])
    starts = {row["instance"]: row for row in steps if row["action"] == "start"}
    grouped: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for step in steps:
        if "native_operation" in templates.get(step.get("configuration_ref", ""), {}):
            value = contract(context, step, templates[step["configuration_ref"]])
            grouped.setdefault(value["native"]["fencer_instance"], []).append(
                (step, value)
            )
    for fencer_id, members in grouped.items():
        require(
            len(members) == 3
            and {v["config"]["node"] for _, v in members}
            == {"postgresql-1", "postgresql-2", "postgresql-3"},
            "NODE_COVERAGE_INVALID",
        )
        first = members[0][1]
        for _, value in members:
            require(
                value["config"]["cluster"] == first["config"]["cluster"]
                and value["config"]["etcd"] == first["config"]["etcd"]
                and value["native"]["etcd_instances"]
                == first["native"]["etcd_instances"],
                "CLUSTER_BINDING_INVALID",
            )
        require(
            len(
                {
                    (v["config"]["daemon_id"], v["config"][key])
                    for _, v in members
                    for key in ("state_volume", "secrets_volume")
                }
            )
            == 6,
            "VOLUME_REUSED",
        )
        require(
            len({(v["binding"]["host"], v["binding"]["port"]) for _, v in members})
            == 3,
            "TARGET_REUSED",
        )
        require(fencer_id in starts, "FENCER_START_REQUIRED")
        fencer = starts[fencer_id]
        require(
            all(step["id"] in ancestors[fencer["id"]] for step, _ in members),
            "INSTALL_DEPENDENCY_REQUIRED",
        )
        etcd = set(first["native"]["etcd_instances"])
        require(
            any(
                row["action"] == "await"
                and etcd <= set(row["instances"])
                and row["id"] in ancestors[fencer["id"]]
                for row in steps
            ),
            "DCS_READINESS_REQUIRED",
        )
        for _, value in members:
            sql = starts[value["native"]["sql_instance"]]
            require(
                any(
                    row["action"] == "await"
                    and fencer_id in row["instances"]
                    and row["id"] in ancestors[sql["id"]]
                    for row in steps
                ),
                "FENCER_READINESS_REQUIRED",
            )


def call(
    plan: Any,
    step: dict[str, Any],
    action: str,
    configuration: str | None,
    evidence: Path,
    sdk: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    require(action in {"plan", "task", "status"}, "ACTION_INVALID")
    value = contract(plan.context, step, plan.templates[step["configuration_ref"]])
    native, binding = value["native"], value["binding"]

    def invoke(request: dict[str, Any]) -> dict[str, Any]:
        return sdk(plan, request, evidence)

    manifest = plan.context.manifests["infrastructure"]
    source = invoke(
        {
            "action": "deliver-source",
            "binding": binding,
            "scope": "infrastructure",
            "target": native["target"]["source_root"],
            "manifest": manifest,
            "archive": value["archive"],
        }
    )
    expected_source = (
        absolute(native["target"]["source_root"])
        / (
            "infrastructure-"
            + hashlib.sha256(preflight.canonical(manifest)).hexdigest()
        )
        / "payload"
    )
    require(
        source.get("status") == "ARTIFACT_MATERIALIZED"
        and source.get("path") == str(expected_source),
        "SOURCE_NOT_DELIVERED",
    )
    scope = (
        "postgresql-node-"
        + uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), step["id"]).hex
    )

    def deliver(files: dict[str, bytes], suffix: str) -> tuple[str, dict[str, str]]:
        package = Path(tempfile.mkdtemp(prefix="postgresql-node-", dir=evidence))
        for name, body in files.items():
            path = package / name
            path.write_bytes(body)
            path.chmod(0o600)
        archive = evidence / ("postgresql-node-" + uuid.uuid4().hex + ".zip")
        packed = invoke(
            {
                "action": "pack",
                "root": str(package),
                "files": sorted(files),
                "scope": scope + suffix,
                "output": str(archive),
            }
        )["manifest"]
        result = invoke(
            {
                "action": "deliver",
                "binding": binding,
                "scope": scope + suffix,
                "target": native["target"]["artifact_root"],
                "manifest": packed,
                "archive": str(archive),
            }
        )
        require(result.get("status") == "ARTIFACT_MATERIALIZED", "INPUTS_NOT_DELIVERED")
        target = absolute(result["path"])
        expected = (
            absolute(native["target"]["artifact_root"])
            / (
                scope
                + suffix
                + "-"
                + hashlib.sha256(preflight.canonical(packed)).hexdigest()
            )
            / "payload"
        )
        require(target == expected, "INPUTS_NOT_DELIVERED")
        return str(target), {
            str(target / name): hashlib.sha256(body).hexdigest()
            for name, body in files.items()
        }

    inputs_root, input_hashes = deliver(
        {name: pinned(row)[1] for name, row in value["private_inputs"].items()},
        "-inputs",
    )
    definition = {
        "schema_version": 1,
        "executor_root": str(expected_source),
        "owner_root": str(expected_source),
        "executor_files": {k: v["sha256"] for k, v in manifest["files"].items()},
        "owner_files": {k: v["sha256"] for k, v in manifest["files"].items()},
        "catalog": "deployment-catalog.json",
        "role": ROLE,
        "image": step["image"],
        "node_configuration_file": str(Path(inputs_root) / "node.json"),
        "capability_file": str(Path(inputs_root) / "capability.json"),
        "credentials": {name: str(Path(inputs_root) / name) for name in CREDENTIALS},
        "runtime_public_keys": [
            str(Path(inputs_root) / ("runtime-" + str(i) + ".pub"))
            for i in range(len(native["runtime_public_keys"]))
        ],
        "inputs": input_hashes,
    }
    body = preflight.canonical(definition) + b"\n"
    definition_root, hashes = deliver({"definition.json": body}, "-definition")
    definition_path = str(Path(definition_root) / "definition.json")
    actual = hashlib.sha256(preflight.canonical(definition)).hexdigest()
    require(configuration is None or actual == configuration, "CONFIGURATION_CHANGED")
    request = {
        "schema_version": 1,
        "operation": str(
            uuid.uuid5(uuid.UUID(plan.workflow["deployment_id"]), step["id"] + "/task")
        ),
        "source_root": str(expected_source),
        "source_files": definition["executor_files"],
        "state_root": str(
            absolute(native["target"]["journal_root"])
            / hashlib.sha256(
                (plan.workflow["deployment_id"] + "/infrastructure/postgresql").encode()
            ).hexdigest()
        ),
        "procedure": PROCEDURE,
        "arguments": [
            "task",
            "--request",
            definition_path,
            "--request-sha256",
            hashes[definition_path],
        ],
        "inputs": {**input_hashes, **hashes},
        "environment": {},
        "timeout_seconds": 900,
    }

    def projection(reply: dict[str, Any]) -> dict[str, Any]:
        require(
            reply.get("status") == "COMMAND_SUCCEEDED"
            and isinstance(reply.get("owner_result"), dict),
            "TASK_RECONCILIATION_REQUIRED",
        )
        result = reply["owner_result"]
        require(result.get("configuration_sha256") == actual, "CONFIGURATION_CHANGED")
        return cast(dict[str, Any], result)

    if action == "status":
        receipt = invoke({"action": "status", "binding": binding, "request": request})
        if receipt.get("status") == "NOT_OBSERVED":
            return {"status": "OWNER_ROLE_ABSENT", "configuration_sha256": actual}
        require(
            projection(receipt).get("status") == "OWNER_TASK_COMPLETED",
            "TASK_RECONCILIATION_REQUIRED",
        )
    elif action == "task":
        require(
            projection(
                invoke({"action": "execute", "binding": binding, "request": request})
            ).get("status")
            == "OWNER_TASK_COMPLETED",
            "TASK_RECONCILIATION_REQUIRED",
        )
    else:
        require(action == "plan", "ACTION_INVALID")
    observation = {
        **request,
        "operation": str(uuid.uuid4()),
        "arguments": [
            "plan" if action == "plan" else "status",
            *request["arguments"][1:],
        ],
    }
    result = projection(
        invoke({"action": "execute", "binding": binding, "request": observation})
    )
    require(
        result.get("status")
        == ("OWNER_NATIVE_PLANNED" if action == "plan" else "OWNER_TASK_COMPLETED"),
        "CURRENT_INSTALLATION_UNCONFIRMED",
    )
    return result
