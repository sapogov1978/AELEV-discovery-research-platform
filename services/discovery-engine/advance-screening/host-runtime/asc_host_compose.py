"""Select a sealed owner recipe without starting containers or exposing env bytes."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_recovery import RecoveryOperator, private, publish, require

KEY = b"AELEV_ASC_DEPLOYMENT_COMPOSE_FILE"
DEFAULT_PROJECT = b"aelev-advance-screening"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sync(directory: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def owned(path: Path, *, directory: bool = False) -> None:
    require(
        not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)),
        "ASC_INSTALL_COMPOSE_PATH_UNSAFE",
    )
    info = path.stat(follow_symlinks=False)
    require(
        (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
        and (directory or info.st_nlink == 1),
        "ASC_INSTALL_COMPOSE_PATH_UNSAFE",
    )
    if os.name == "nt":
        if not directory:
            artifacts.check_private(path)
    else:
        require(
            info.st_uid == os.getuid() and not info.st_mode & 0o022,
            "ASC_INSTALL_COMPOSE_PATH_UNSAFE",
        )


def source(directory: Path, entry_sha256: str) -> Path:
    require(directory.is_absolute(), "ASC_INSTALL_COMPOSE_PATH_UNSAFE")
    owned(directory, directory=True)
    entry = directory / "compose.yml"
    owned(entry)
    require(
        digest(entry.read_bytes()) == entry_sha256, "ASC_INSTALL_COMPOSE_ENTRY_CHANGED"
    )
    env = directory / ".env"
    private(env)
    require(env.stat().st_size <= 1048576, "ASC_INSTALL_COMPOSE_ENV_TOO_LARGE")
    return env


def selected(
    raw: bytes, project: str, relative: str, *, adopt_default_project: bool = False
) -> bytes:
    """Preserve every unrelated byte; reject ambiguous/multiline env syntax."""
    lines = raw.splitlines(keepends=True)
    project_values: list[bytes] = []
    project_indices: list[int] = []
    selector_indices: list[int] = []
    newline = b"\r\n" if b"\r\n" in raw else b"\n"
    for index, line in enumerate(lines):
        body = line.rstrip(b"\r\n")
        if not body.strip() or body.lstrip().startswith(b"#"):
            continue
        match = re.fullmatch(rb"(?:export[ \t]+)?([A-Z][A-Z0-9_]*)=(.*)", body)
        require(match is not None, "ASC_INSTALL_COMPOSE_ENV_AMBIGUOUS")
        assert match is not None
        name, value = match.groups()
        # An unterminated quoted value may consume a later selector as data.
        if value.startswith((b"'", b'"')):
            require(
                len(value) >= 2 and value[-1:] == value[:1],
                "ASC_INSTALL_COMPOSE_ENV_AMBIGUOUS",
            )
            value = value[1:-1]
        if name == b"AELEV_ASC_COMPOSE_PROJECT":
            project_values.append(value)
            project_indices.append(index)
        if name == KEY:
            selector_indices.append(index)
    require(
        re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project) is not None
        and (
            project_values == [project.encode()]
            or adopt_default_project
            and project_values == [DEFAULT_PROJECT]
        )
        and len(selector_indices) <= 1,
        "ASC_INSTALL_COMPOSE_ENV_SCOPE_INVALID",
    )
    if project_values != [project.encode()]:
        # The legacy standalone default is not the authoritative project of an
        # adopted installation. Publication is allowed only after the canonical
        # activation receipt has proved the actual project and exact roles.
        lines[project_indices[0]] = (
            b"AELEV_ASC_COMPOSE_PROJECT=" + project.encode() + newline
        )
    replacement = KEY + b"='" + relative.encode() + b"'" + newline
    if selector_indices:
        lines[selector_indices[0]] = replacement
    else:
        if lines and not lines[-1].endswith(b"\n"):
            lines[-1] += newline
        lines.append(replacement)
    return b"".join(lines)


def preflight(directory: Path | None, project: str, remove_predecessors: bool) -> None:
    if directory is None:
        return
    require(remove_predecessors, "ASC_INSTALL_COMPOSE_RETIREMENT_REQUIRED")
    owned(directory, directory=True)
    entry = directory / "compose.yml"
    owned(entry)
    env = source(directory, digest(entry.read_bytes()))
    selected(
        env.read_bytes(),
        project,
        "./runtime/installed/preflight/runtime.compose.json",
        adopt_default_project=True,
    )


def save_once(path: Path, raw: bytes) -> None:
    publish(path, raw)
    sync(path.parent)


def hashes(
    client: RecoveryOperator, directory: Path, env: Path, recipe: Path
) -> dict[str, str]:
    raw = client.command(
        "compose",
        "--project-name",
        client.project,
        "--project-directory",
        str(directory),
        "--env-file",
        str(env),
        "--profile",
        "*",
        "-f",
        str(recipe),
        "config",
        "--hash",
        "*",
    )
    require(len(raw) <= 65536, "ASC_INSTALL_COMPOSE_HASHES_INVALID")
    result: dict[str, str] = {}
    for line in raw.decode().splitlines():
        match = re.fullmatch(r"(advance-screening-[a-z-]+) ([a-f0-9]{64})", line)
        require(
            match is not None and match[1] not in result,
            "ASC_INSTALL_COMPOSE_HASHES_INVALID",
        )
        assert match is not None
        result[match[1]] = match[2]
    return result


def install(
    value: dict[str, Any], client: RecoveryOperator, installation: str, directory: Path
) -> dict[str, Any]:
    fields = {
        "owner",
        "schema_version",
        "installation_id",
        "project",
        "daemon_id",
        "code",
        "generation",
        "activation_sha256",
        "recipe_sha256",
        "recipe_base64",
        "entry_sha256",
        "service_hashes",
        "predecessors_removed",
        "recovery_transferred",
        "installation_ready",
        "queue_resumed",
    }
    require(
        set(value) == fields
        and value.get("owner") == "advance-screening"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("installation_id") == installation
        and value.get("project") == client.project
        and value.get("daemon_id") == client.daemon
        and value.get("code") == "ASC_INSTALL_COMPOSE_PUBLICATION_PREPARED"
        and value.get("predecessors_removed") is True
        and value.get("recovery_transferred") is True
        and value.get("installation_ready") is False
        and value.get("queue_resumed") is False
        and all(
            isinstance(value.get(k), str) and re.fullmatch(r"[a-f0-9]{64}", value[k])
            for k in (
                "generation",
                "activation_sha256",
                "recipe_sha256",
                "entry_sha256",
            )
        ),
        "ASC_INSTALL_COMPOSE_EXPORT_INVALID",
    )
    require(
        isinstance(value["recipe_base64"], str)
        and len(value["recipe_base64"]) <= 1048576,
        "ASC_INSTALL_COMPOSE_EXPORT_INVALID",
    )
    try:
        raw = base64.b64decode(value["recipe_base64"], validate=True)
        raw_model = json.loads(raw)
        require(isinstance(raw_model, dict), "ASC_INSTALL_COMPOSE_EXPORT_INVALID")
        model = cast(dict[str, Any], raw_model)
    except (ValueError, TypeError):
        raise ValueError("ASC_INSTALL_COMPOSE_EXPORT_INVALID") from None
    raw_hashes = value["service_hashes"]
    require(isinstance(raw_hashes, dict), "ASC_INSTALL_COMPOSE_EXPORT_INVALID")
    service_hashes = cast(dict[str, Any], raw_hashes)
    require(
        digest(raw) == value["recipe_sha256"]
        and model.get("name") == client.project
        and b"$" not in raw
        and isinstance(model.get("services"), dict)
        and set(service_hashes) == set(model["services"])
        and all(
            isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h)
            for h in service_hashes.values()
        ),
        "ASC_INSTALL_COMPOSE_EXPORT_INVALID",
    )
    require(
        client.command("info", "--format", "{{.ID}}").decode().strip() == client.daemon,
        "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
    )
    env = source(directory, value["entry_sha256"])
    private(client.cache, directory=True)
    state = client.cache / "compose-publication"
    state.mkdir(mode=0o700, exist_ok=True)
    private(state, directory=True)
    binding = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "project": client.project,
        "daemon_id": client.daemon,
        "directory": str(directory),
        "entry_sha256": value["entry_sha256"],
    }
    save_once(state / "binding.json", json.dumps(binding, sort_keys=True).encode())
    generation = value["generation"]
    operation = state / generation
    operation.mkdir(mode=0o700, exist_ok=True)
    private(operation, directory=True)
    recipe_directory = directory / "runtime" / "installed" / generation
    for parent in (directory / "runtime", recipe_directory.parent, recipe_directory):
        parent.mkdir(mode=0o700, exist_ok=True)
        owned(parent, directory=True)
    recipe = recipe_directory / "runtime.compose.json"
    save_once(recipe, raw)
    relative = "./runtime/installed/" + generation + "/runtime.compose.json"
    original = operation / "original.env"
    if not original.exists() and not original.is_symlink():
        previous = env.read_bytes()
        active = state / "active.json"
        if active.exists() or active.is_symlink():
            private(active)
            raw_old = json.loads(active.read_bytes())
            require(
                isinstance(raw_old, dict), "ASC_INSTALL_COMPOSE_ACTIVE_SCOPE_INVALID"
            )
            old = cast(dict[str, Any], raw_old)
            require(
                all(old.get(k) == item for k, item in binding.items())
                and isinstance(old.get("generation"), str)
                and re.fullmatch(r"[a-f0-9]{64}", old["generation"]) is not None
                and old.get("relative")
                == "./runtime/installed/" + old["generation"] + "/runtime.compose.json",
                "ASC_INSTALL_COMPOSE_ACTIVE_SCOPE_INVALID",
            )
            require(
                digest(previous) == old["env_sha256"], "ASC_INSTALL_COMPOSE_ENV_CHANGED"
            )
            old_recipe = directory / old["relative"]
            private(old_recipe)
            require(
                digest(old_recipe.read_bytes()) == old["recipe_sha256"],
                "ASC_INSTALL_COMPOSE_RECIPE_CHANGED",
            )
        else:
            # First migration must not silently replace an unknown selection.
            selectors = [
                line
                for line in previous.splitlines()
                if re.match(rb"(?:export[ \t]+)?" + KEY + rb"=", line)
            ]
            require(
                not selectors
                or selectors[0].split(b"=", 1)[1].strip(b"'\"")
                in {b"", b"./compose.source.yml"},
                "ASC_INSTALL_COMPOSE_UNKNOWN_SELECTION",
            )
        save_once(original, previous)
    private(original)
    before = original.read_bytes()
    after = selected(before, client.project, relative, adopt_default_project=True)
    intent = {
        **binding,
        "generation": generation,
        "recipe_sha256": value["recipe_sha256"],
        "relative": relative,
        "before_sha256": digest(before),
        "env_sha256": digest(after),
        "service_hashes": value["service_hashes"],
    }
    save_once(operation / "intent.json", json.dumps(intent, sort_keys=True).encode())
    candidate = operation / "selected.env"
    save_once(candidate, after)
    require(
        hashes(client, directory, Path(os.devnull), recipe) == value["service_hashes"]
        and hashes(client, directory, candidate, directory / "compose.yml")
        == value["service_hashes"],
        "ASC_INSTALL_COMPOSE_HOST_HASH_MISMATCH",
    )
    source(directory, value["entry_sha256"])
    require(env.read_bytes() in (before, after), "ASC_INSTALL_COMPOSE_ENV_CHANGED")
    if env.read_bytes() != after:
        descriptor, name = tempfile.mkstemp(prefix=".asc-selector-", dir=directory)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(after)
                stream.flush()
                os.fsync(stream.fileno())
            artifacts.private(temporary)
            require(env.read_bytes() == before, "ASC_INSTALL_COMPOSE_ENV_CHANGED")
            os.replace(temporary, env)
            sync(directory)
        finally:
            temporary.unlink(missing_ok=True)
    require(
        hashes(client, directory, env, directory / "compose.yml")
        == value["service_hashes"],
        "ASC_INSTALL_COMPOSE_HOST_HASH_MISMATCH",
    )
    require(env.read_bytes() == after, "ASC_INSTALL_COMPOSE_ENV_CHANGED")
    artifacts.save(state / "active.json", intent)
    sync(state)
    save_once(operation / "complete.json", json.dumps(intent, sort_keys=True).encode())
    return {
        **binding,
        "code": "ASC_INSTALL_COMPOSE_SELECTED_HOST_TASKS_PENDING",
        "generation": generation,
        "recipe_sha256": value["recipe_sha256"],
        "compose_selected": True,
        "predecessors_removed": True,
        "recovery_transferred": True,
        "installation_ready": False,
        "queue_resumed": False,
    }
