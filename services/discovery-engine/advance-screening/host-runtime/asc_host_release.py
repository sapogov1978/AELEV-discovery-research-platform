"""Publish a sealed, narrowly scoped release generation for an installed service."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import tempfile
from pathlib import Path
from typing import Any, cast

import asc_host_compose

ALLOWED_SERVICES = frozenset(
    {"advance-screening-api", "advance-screening-status-publisher"}
)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def current(raw: bytes, directory: Path) -> Path:
    matches: list[str] = []
    for line in raw.splitlines():
        if line.startswith(b"AELEV_ASC_DEPLOYMENT_COMPOSE_FILE="):
            value = line.split(b"=", 1)[1].decode()
            parsed = shlex.split(value)
            if len(parsed) != 1:
                raise ValueError("ASC_RELEASE_SELECTOR_INVALID")
            matches.extend(parsed)
    if len(matches) != 1:
        raise ValueError("ASC_RELEASE_SELECTOR_INVALID")
    path = (directory / matches[0]).resolve()
    runtime = (directory / "runtime").resolve()
    if not path.is_relative_to(runtime) or not path.is_file() or path.is_symlink():
        raise ValueError("ASC_RELEASE_SELECTOR_UNSAFE")
    asc_host_compose.owned(path)
    return path


def setting(raw: bytes, name: str) -> str:
    prefix = (name + "=").encode()
    matches: list[str] = []
    for line in raw.splitlines():
        if line.startswith(prefix):
            parsed = shlex.split(line.split(b"=", 1)[1].decode())
            if len(parsed) != 1:
                raise ValueError("ASC_RELEASE_SETTING_INVALID")
            matches.extend(parsed)
    if len(matches) != 1 or not matches[0]:
        raise ValueError("ASC_RELEASE_SETTING_INVALID")
    return matches[0]


def status_configuration(
    service: dict[str, Any], identity_url: str, revision: str
) -> bool:
    environment = service.get("environment")
    extra_hosts = service.get("extra_hosts")
    if not isinstance(environment, dict) or not isinstance(extra_hosts, dict):
        return False
    typed_environment = cast(dict[str, object], environment)
    typed_extra_hosts = cast(dict[str, object], extra_hosts)
    return (
        typed_environment.get("AELEV_ASC_PRESENTATION_UI_IDENTITY_URL") == identity_url
        and typed_environment.get("AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION")
        == revision
        and typed_extra_hosts.get("host.docker.internal") == "host-gateway"
        and typed_extra_hosts.get("keycloak") == "host-gateway"
    )


def configure_status(service: dict[str, Any], identity_url: str, revision: str) -> None:
    environment = service.get("environment")
    extra_hosts = service.get("extra_hosts")
    if not isinstance(environment, dict) or not isinstance(extra_hosts, dict):
        raise ValueError("ASC_RELEASE_STATUS_CONFIGURATION_INVALID")
    typed_environment = cast(dict[str, object], environment)
    typed_extra_hosts = cast(dict[str, object], extra_hosts)
    typed_environment["AELEV_ASC_PRESENTATION_UI_IDENTITY_URL"] = identity_url
    typed_environment["AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION"] = revision
    typed_extra_hosts["host.docker.internal"] = "host-gateway"
    typed_extra_hosts["keycloak"] = "host-gateway"


def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
    descriptor, name = tempfile.mkstemp(prefix=".release-", dir=path.parent)
    temporary = Path(name)
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        asc_host_compose.sync(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def publish(
    directory: Path,
    *,
    project: str,
    installation_id: str,
    image: str,
    services: frozenset[str],
) -> dict[str, object]:
    directory = directory.resolve()
    asc_host_compose.owned(directory, directory=True)
    if (
        services != ALLOWED_SERVICES
        or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project) is None
        or re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            installation_id,
        )
        is None
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
    ):
        raise ValueError("ASC_RELEASE_SCOPE_INVALID")
    env = directory / ".env"
    asc_host_compose.owned(env)
    env_raw = env.read_bytes()
    identity_url = setting(env_raw, "AELEV_ASC_PRESENTATION_UI_IDENTITY_URL")
    revision = setting(env_raw, "AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION")
    if (
        re.fullmatch(r"https://keycloak:[1-9][0-9]{0,4}", identity_url) is None
        or re.fullmatch(r"[1-9][0-9]{0,8}", revision) is None
    ):
        raise ValueError("ASC_RELEASE_STATUS_CONFIGURATION_INVALID")
    source = current(env_raw, directory)
    source_raw = source.read_bytes()
    loaded: object = json.loads(source_raw)
    if not isinstance(loaded, dict):
        raise ValueError("ASC_RELEASE_RECIPE_INVALID")
    model = cast(dict[str, Any], loaded)
    raw_services = model.get("services")
    if model.get("name") != project or not isinstance(raw_services, dict):
        raise ValueError("ASC_RELEASE_RECIPE_INVALID")
    recipe_services = cast(dict[str, Any], raw_services)
    if not services.issubset(recipe_services):
        raise ValueError("ASC_RELEASE_SERVICE_MISSING")
    existing_generation = source.parent.name
    existing_receipt = source.parent / "release.json"
    existing_services = [
        cast(dict[str, Any], recipe_services[name]) for name in services
    ]
    existing_status = cast(
        dict[str, Any], recipe_services["advance-screening-status-publisher"]
    )
    if (
        re.fullmatch(r"[a-f0-9]{64}", existing_generation) is not None
        and existing_receipt.is_file()
        and all(
            service.get("image") == image
            and cast(dict[str, object], service.get("labels", {})).get(
                "io.aelev.release-generation"
            )
            == existing_generation
            for service in existing_services
        )
        and status_configuration(existing_status, identity_url, revision)
    ):
        loaded_receipt: object = json.loads(existing_receipt.read_bytes())
        if not isinstance(loaded_receipt, dict):
            raise ValueError("ASC_RELEASE_RECEIPT_INVALID")
        result = cast(dict[str, object], loaded_receipt)
        if (
            result.get("generation") != existing_generation
            or result.get("image") != image
            or result.get("services") != sorted(services)
            or result.get("recipe_sha256") != digest(source_raw)
        ):
            raise ValueError("ASC_RELEASE_RECEIPT_INVALID")
        return result
    selection = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation_id,
        "project": project,
        "source_recipe_sha256": digest(source_raw),
        "image": image,
        "services": sorted(services),
        "presentation_identity_url": identity_url,
        "presentation_revision": revision,
    }
    generation = digest(json.dumps(selection, sort_keys=True).encode())
    for service_name in services:
        service = cast(dict[str, Any], recipe_services[service_name])
        labels = service.setdefault("labels", {})
        if not isinstance(labels, dict):
            raise ValueError("ASC_RELEASE_LABELS_INVALID")
        typed_labels = cast(dict[str, object], labels)
        if (
            typed_labels.get("io.aelev.owner") != "advance-screening"
            or typed_labels.get("io.aelev.installation") != installation_id
            or typed_labels.get("io.aelev.project") != project
        ):
            raise ValueError("ASC_RELEASE_IDENTITY_INVALID")
        service["image"] = image
        typed_labels["io.aelev.release-generation"] = generation
    configure_status(
        cast(dict[str, Any], recipe_services["advance-screening-status-publisher"]),
        identity_url,
        revision,
    )
    recipe_raw = encode(model)
    root = directory / "runtime" / "installed" / generation
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    recipe = root / "runtime.compose.json"
    receipt = root / "release.json"
    result: dict[str, object] = {
        **selection,
        "generation": generation,
        "recipe_sha256": digest(recipe_raw),
        "relative": f"./runtime/installed/{generation}/runtime.compose.json",
        "runtime_mutations": 0,
    }
    receipt_raw = encode(result)
    for path, raw in ((recipe, recipe_raw), (receipt, receipt_raw)):
        if path.exists():
            if path.read_bytes() != raw:
                raise ValueError("ASC_RELEASE_GENERATION_COLLISION")
        else:
            atomic(path, raw)
    selected = asc_host_compose.selected(
        env_raw, project, cast(str, result["relative"])
    )
    if selected != env_raw:
        atomic(env, selected)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--image", required=True)
    arguments = parser.parse_args()
    result = publish(
        arguments.directory,
        project=arguments.project,
        installation_id=arguments.installation_id,
        image=arguments.image,
        services=ALLOWED_SERVICES,
    )
    print(
        json.dumps(
            {
                "generation": result["generation"],
                "recipe_sha256": result["recipe_sha256"],
                "services": result["services"],
                "runtime_mutations": result["runtime_mutations"],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
