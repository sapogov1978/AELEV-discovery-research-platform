"""Rebuild public migration bindings from exact own instances, never name guesses."""

from __future__ import annotations

import io
import json
import re
import tarfile
import uuid
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from .events import digest, encode, object_value
from .installation_docker import LIMIT, Docker
from .installation_inventory import ROLES, SQL_ROLES, collect
from .installation_networks import capture as capture_networks
from .installation_plan import Plan
from .installation_state import capture as capture_state
from .installation_ui import public_url, ui_files
from .model_runtime import ModelUnavailable
from .qwen import verify_release

PREFIX = "AELEV_ASC_"
OWNER = "advance-screening"
IDENTIFIER = r"[A-Za-z0-9_.-]{1,128}"
STRING = r'"(?:[^"\\\r\n]|\\.){1,2048}"'
LITERAL_FALLBACK = "(" + STRING + r"(?:\s*\?\?\s*" + STRING + ")?)"


def archive_files(raw: bytes) -> dict[str, bytes]:
    """Read a bounded uncompressed Docker archive without extracting any member."""
    if not 0 < len(raw) <= LIMIT:
        raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
    result: dict[str, bytes] = {}
    size = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for index, member in enumerate(archive):
                path = PurePosixPath(member.name)
                if (
                    index >= 512
                    or path.is_absolute()
                    or ".." in path.parts
                    or len(member.name) > 256
                    or any(c in member.name for c in "\r\n\x00")
                    or not (member.isdir() or member.isfile())
                ):
                    raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
                if member.isdir():
                    continue
                name = str(path)
                size += member.size
                if (
                    name in result
                    or not 0 <= member.size <= 2 * 1024**2
                    or size > LIMIT
                    or member.mode & 0o022
                ):
                    raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
                value = stream.read(member.size + 1)
                if len(value) != member.size:
                    raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
                result[name] = value
    except (tarfile.TarError, UnicodeError, OSError):
        raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID") from None
    return result


def single_file(raw: bytes, name: str) -> bytes:
    files = archive_files(raw)
    if set(files) != {name} or not files[name]:
        raise ValueError("ASC_INSTALL_PUBLIC_ARCHIVE_INVALID")
    return files[name]


def checked_ui(value: dict[str, Any]) -> dict[str, Any]:
    """Reuse the shipped UI renderer as the source of its exact public settings."""
    try:
        if type(value.get("schema_version")) is not int:
            raise ValueError("ASC_INSTALL_UI_SOURCE_INVALID")
        settings = {
            PREFIX + "UI_IDENTITY_URL": value["keycloak_url"],
            PREFIX + "UI_IDENTITY_REALM": value["keycloak_realm"],
            PREFIX + "UI_OIDC_CLIENT_ID": value["keycloak_client_id"],
            PREFIX + "PLATFORM_UI_ORIGIN": value["platform_ui_origin"],
        }
        if any(not isinstance(v, str) for v in settings.values()):
            raise ValueError("ASC_INSTALL_UI_SOURCE_INVALID")
        rendered = ui_files(settings, "__KEYCLOAK_ORIGIN__ __PLATFORM_UI_ORIGIN__")
        if json.loads(rendered["public/runtime-config.json"]) != value:
            raise ValueError("ASC_INSTALL_UI_SOURCE_INVALID")
        public_url(value["keycloak_url"], origin_only=True)
    except (ValueError, TypeError, KeyError):
        raise ValueError("ASC_INSTALL_UI_SOURCE_INVALID") from None
    return value


def legacy_ui(files: dict[str, bytes], platform: str) -> dict[str, Any]:
    """Recognize only the shipped literal Keycloak initializer; never evaluate JS."""
    pattern = re.compile(
        r"\{\s*url\s*:\s*(?:[\w$]+\?\.keycloak_url\?\?)?"
        + LITERAL_FALLBACK
        + r",\s*realm\s*:\s*(?:[\w$]+\?\.keycloak_realm\?\?)?"
        + LITERAL_FALLBACK
        + r",\s*clientId\s*:\s*(?:[\w$]+\?\.keycloak_client_id\?\?)?"
        + LITERAL_FALLBACK
        + r"\s*\}"
    )
    found: list[tuple[str, str, str]] = []
    for name, raw in files.items():
        if name.startswith("assets/") and name.endswith(".js"):
            found.extend(pattern.findall(raw.decode("utf-8")))
    if len(found) != 1:
        raise ValueError("ASC_INSTALL_UI_SOURCE_UNRECOGNISED")

    # Vite retains the env literal followed by the source's default literal.
    # A JSON string is never nullish: select the first, but validate both.
    def literal(expression: str) -> str:
        try:
            values = [json.loads(item) for item in re.findall(STRING, expression)]
        except json.JSONDecodeError:
            raise ValueError("ASC_INSTALL_UI_SOURCE_UNRECOGNISED") from None
        return str(values[0])

    url, realm, client = (literal(item) for item in found[0])
    return checked_ui(
        {
            "owner": OWNER,
            "schema_version": 1,
            "keycloak_url": url,
            "keycloak_realm": realm,
            "keycloak_client_id": client,
            "platform_ui_origin": platform,
        }
    )


def required(values: dict[str, Any], suffix: str, pattern: str) -> str:
    value = values.get(PREFIX + suffix)
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INVALID")
    return value


@dataclass(frozen=True)
class ExistingBindings:
    """An immutable projection; the inventory and source artifacts remain canonical."""

    document: bytes
    release: bytes = field(repr=False)

    def public(self) -> dict[str, Any]:
        return object_value(json.loads(self.document))

    def overrides(self, plan: Plan) -> dict[str, str]:
        value = self.public()
        ui = value["ui"]
        if (
            plan.installation_id != value["installation_id"]
            or plan.control.project != value["source_project"]
            or plan.environment != value["environment"]
            or plan.identity.public_url != ui["keycloak_url"]
            or plan.identity.realm != ui["keycloak_realm"]
            or plan.observability.platform_url != value["status_url"]
            or plan.observability.platform_audience != value["status_audience"]
            or plan.control.ui_url != value["ui_url"]
            or plan.control.api_url + "/docs" != value["swagger_url"]
        ):
            raise ValueError("ASC_INSTALL_EXISTING_SCOPE_CHANGE_REQUIRES_PLAN")
        overrides = {
            PREFIX + "OIDC_CLIENT_ID": value["swagger_client_id"],
            PREFIX + "UI_OIDC_CLIENT_ID": ui["keycloak_client_id"],
            PREFIX + "PLATFORM_UI_ORIGIN": ui["platform_ui_origin"],
            PREFIX + "PRESENTATION_UI_CLIENT_ID": value["status_client_id"],
            PREFIX + "PRESENTATION_UI_MODULE_ID": value["installation_id"],
            PREFIX
            + "PRESENTATION_UI_DESCRIPTION_REVISION": value["description_revision"],
            PREFIX + "PRESENTATION_UI_INTERVAL_SECONDS": value["interval_seconds"],
            PREFIX + "PRESENTATION_UI_TIMEOUT_SECONDS": value["timeout_seconds"],
            PREFIX + "MODEL_DIGEST": value["model_digest"],
            PREFIX
            + "LORA_VALIDATION_CONFIRMED": str(
                value["lora_validation_confirmed"]
            ).lower(),
        }
        if "status_identity_url" in value:
            overrides[PREFIX + "PRESENTATION_UI_IDENTITY_URL"] = value[
                "status_identity_url"
            ]
        return overrides


def derive(
    inventory: dict[str, Any],
    ui: dict[str, Any],
    release: bytes,
    proof: dict[str, str],
    state: dict[str, Any] | None = None,
    networks: dict[str, Any] | None = None,
) -> ExistingBindings:
    """Preserve identities and exact release bytes; create no model admission."""
    members = {row["role"]: row for row in inventory["containers"]}
    if (
        inventory.get("owner") != OWNER
        or type(inventory.get("schema_version")) is not int
        or inventory["schema_version"] != 1
        or set(members) != ROLES
        or len(inventory["containers"]) != len(ROLES)
    ):
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INVALID")
    identifier = inventory["installation_id"]
    if str(uuid.UUID(identifier)) != identifier or not uuid.UUID(identifier).int:
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INVALID")
    ui = checked_ui(ui)
    api, status = (
        members["api"]["environment"],
        members["status-publisher"]["environment"],
    )
    swagger = required(api, "OIDC_CLIENT_ID", IDENTIFIER)
    environment = required(api, "ENVIRONMENT", r"local|test|production")
    issuer = ui["keycloak_url"] + "/realms/" + ui["keycloak_realm"]
    for role in SQL_ROLES:
        values = members[role]["environment"]
        if (
            values.get(PREFIX + "OIDC_CLIENT_ID") != swagger
            or values.get(PREFIX + "OIDC_AUDIENCE") != "advance-screening"
            or values.get(PREFIX + "OIDC_ISSUER") != issuer
            or values.get(PREFIX + "ENVIRONMENT") != environment
            or values.get(PREFIX + "MODE") != "SERVICE"
        ):
            raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INCONSISTENT")
    model = required(
        members["worker"]["environment"], "MODEL_DIGEST", r"sha256:[a-f0-9]{64}"
    )
    if (
        members["trainer"]["environment"].get(PREFIX + "MODEL_DIGEST") != model
        or status.get(PREFIX + "PRESENTATION_UI_MODULE_ID") != identifier
        or status.get(PREFIX + "PRESENTATION_UI_REALM") != ui["keycloak_realm"]
    ):
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INCONSISTENT")
    status_client = required(status, "PRESENTATION_UI_CLIENT_ID", IDENTIFIER)
    if len({swagger, status_client, ui["keycloak_client_id"]}) != 3:
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INCONSISTENT")
    try:
        verify_release(release, model, environment=environment)
    except ModelUnavailable:
        raise ValueError("ASC_INSTALL_EXISTING_MODEL_INVALID") from None
    confirmations = {
        members[role]["environment"][PREFIX + "LORA_VALIDATION_CONFIRMED"]
        for role in ("worker", "trainer")
        if PREFIX + "LORA_VALIDATION_CONFIRMED" in members[role]["environment"]
    } or {"false"}
    if len(confirmations) != 1 or not confirmations <= {"true", "false"}:
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INCONSISTENT")
    value: dict[str, Any] = {
        "owner": OWNER,
        "schema_version": 1,
        "installation_id": identifier,
        "source_project": inventory["source_project"],
        "environment": environment,
        "inventory_sha256": digest(encode(inventory)),
        "source_artifacts": proof,
        "ui": ui,
        "swagger_client_id": swagger,
        "status_client_id": status_client,
        "status_audience": required(status, "PRESENTATION_UI_AUDIENCE", IDENTIFIER),
        "status_url": status[PREFIX + "PRESENTATION_UI_URL"],
        "status_identity_url": required(
            status, "PRESENTATION_UI_IDENTITY_URL", r"https://[^\s]+"
        ),
        "description_revision": required(
            status, "PRESENTATION_UI_DESCRIPTION_REVISION", r"[1-9][0-9]{0,8}"
        ),
        "interval_seconds": required(
            status,
            "PRESENTATION_UI_INTERVAL_SECONDS",
            r"[1-9][0-9]{0,4}(?:\.[0-9]{1,3})?",
        ),
        "timeout_seconds": required(
            status,
            "PRESENTATION_UI_TIMEOUT_SECONDS",
            r"[1-9][0-9]{0,3}(?:\.[0-9]{1,3})?",
        ),
        "ui_url": status[PREFIX + "PRESENTATION_UI_PUBLIC_URL"],
        "swagger_url": status[PREFIX + "PRESENTATION_UI_SWAGGER_URL"],
        "model_digest": model,
        "lora_validation_confirmed": confirmations == {"true"},
        "state_volumes": state or {},
        "source_instances": {
            role: {
                key: (row[key].removeprefix("/") if key == "name" else row[key])
                for key in (
                    "container_id",
                    "name",
                    "image_id",
                    "restart_policy",
                    "restart_count",
                )
            }
            for role, row in sorted(members.items())
        },
    }
    public_url(value["ui_url"], origin_only=True)
    public_url(value["swagger_url"])
    public_url(value["status_url"], origin_only=True)
    public_url(value["status_identity_url"], origin_only=True)
    if networks is not None:
        value["source_networks"] = networks
    return ExistingBindings(encode(value), release)


def capture(docker: Docker, inventory: dict[str, Any]) -> ExistingBindings:
    """Classify malformed public bytes without disguising Docker observation loss."""
    try:
        return _capture(docker, inventory)
    except (json.JSONDecodeError, UnicodeError, KeyError, TypeError):
        raise ValueError("ASC_INSTALL_PUBLIC_SOURCE_INVALID") from None
    except ValueError as error:
        if str(error).startswith("ASC_UI_CONFIG_"):
            raise ValueError("ASC_INSTALL_PUBLIC_SOURCE_INVALID") from None
        raise


def _capture(docker: Docker, inventory: dict[str, Any]) -> ExistingBindings:
    """Read twice before staging; no file extraction, execution, or source writes."""
    if (
        inventory["installation_id"] != docker.installation_id
        or inventory["source_project"] != docker.project
    ):
        raise ValueError("ASC_INSTALL_EXISTING_BINDINGS_INVALID")
    request = {
        "owner": OWNER,
        "schema_version": 1,
        "installation_id": docker.installation_id,
        "project": docker.project,
        "targets": [
            {k: m[k] for k in ("role", "container_id", "image_id")}
            for m in inventory["containers"]
        ],
    }
    if collect(docker, request) != inventory:
        raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
    members = {row["role"]: row for row in inventory["containers"]}

    def read() -> (
        tuple[dict[str, Any], bytes, dict[str, str], dict[str, Any], dict[str, Any]]
    ):
        source = members["ui"]
        assets = archive_files(docker.read_public(source, "ui-assets"))
        nginx = single_file(docker.read_public(source, "ui-nginx"), "default.conf")
        directives = re.findall(r'frame-ancestors\s+([^;"\n]+)', nginx.decode())
        origins = [
            token for line in directives for token in line.split() if token != "'self'"
        ]
        if len(directives) != 1 or len(origins) != 1:
            raise ValueError("ASC_INSTALL_UI_SOURCE_INCONSISTENT")
        platform = origins[0]
        public_url(platform, origin_only=True)
        mounted = any(item["target"] == "/run/aelev-ui" for item in source["mounts"])
        raw_settings = (
            single_file(
                docker.read_public(source, "ui-settings"), "runtime-config.json"
            )
            if mounted
            else assets.get("runtime-config.json")
        )
        ui = (
            checked_ui(object_value(json.loads(raw_settings)))
            if raw_settings
            else legacy_ui(assets, platform)
        )
        if ui["platform_ui_origin"] != platform:
            raise ValueError("ASC_INSTALL_UI_SOURCE_INCONSISTENT")
        worker = members["worker"]
        name = PurePosixPath(worker["environment"][PREFIX + "MODEL_FILE"]).name
        release = single_file(docker.read_public(worker, "model-release"), name)
        trainer = members["trainer"]
        name = PurePosixPath(trainer["environment"][PREFIX + "MODEL_FILE"]).name
        if single_file(docker.read_public(trainer, "model-release"), name) != release:
            raise ValueError("ASC_INSTALL_EXISTING_MODEL_CHANGED")
        proof = {
            "ui_assets": digest(
                encode({k: digest(v) for k, v in sorted(assets.items())})
            ),
            "ui_nginx": digest(nginx),
            "ui_settings": digest(raw_settings) if raw_settings else digest(encode(ui)),
            "model_release": digest(release),
        }
        state = capture_state(docker, inventory)
        proof["state_volumes"] = digest(encode(state))
        networks = capture_networks(docker, inventory)
        proof["source_networks"] = digest(encode(networks))
        return ui, release, proof, state, networks

    first = read()
    result = derive(inventory, *first)
    if read() != first or collect(docker, request) != inventory:
        raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
    return result
