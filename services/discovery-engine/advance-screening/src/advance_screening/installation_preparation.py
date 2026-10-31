"""One durable configuration phase; this does not provision or start a service."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from .installation_bindings import ExistingBindings
from .installation_configuration import (
    control_model,
    environment,
    frontend,
    observation_files,
)
from .installation_docker import Docker, network_matches
from .installation_files import atomic
from .installation_generated_material import stage as stage_generated
from .installation_journal import Journal
from .installation_material import existing
from .installation_networks import preserve as preserve_networks
from .installation_networks import verify as verify_networks
from .installation_plan import Plan
from .installation_selection import render as render_images
from .installation_state import preserve
from .installation_ui import ui_files
from .json_codec import encode

ROOT = Path(__file__).resolve().parents[2]
HELPER = "advance_screening.installation_material"
TARGET = "/var/lib/aelev-material"
Resolver = Callable[[Plan], dict[str, Any]]


def resolve(plan: Plan) -> dict[str, Any]:
    """Compile the shipped recipe, never load a working .env or Docker context."""
    variables = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AELEV_", "COMPOSE_", "DOCKER_"))
    }
    variables.update(environment(plan))
    try:
        completed = subprocess.run(
            [
                "docker",
                "--host",
                "unix:///var/run/docker.sock",
                "compose",
                "--project-name",
                plan.control.project,
                "--env-file",
                os.devnull,
                "--profile",
                "*",
                "-f",
                str(ROOT / "compose.source.yml"),
                "config",
                "--no-env-resolution",
                "--format",
                "json",
            ],
            env=variables,
            check=False,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("ASC_INSTALL_RECIPE_COMPILATION_FAILED") from None
    if completed.returncode or len(completed.stdout) > 2 * 1024 * 1024:
        raise ValueError("ASC_INSTALL_RECIPE_COMPILATION_FAILED")
    value = json.loads(completed.stdout)
    if not isinstance(value, dict):
        raise ValueError("ASC_INSTALL_RECIPE_COMPILATION_FAILED")
    return cast(dict[str, Any], value)


def artifacts(
    plan: Plan,
    *,
    resolver: Resolver = resolve,
    existing: ExistingBindings | None = None,
    selected_images: dict[str, str] | None = None,
) -> tuple[dict[str, bytes], dict[str, dict[str, bytes]]]:
    """Return one canonical recipe and exact public volume bundles."""
    routes = dict.fromkeys(plan.host_gateway_aliases, "host-gateway")
    values = environment(plan, existing=existing)
    resolved = copy.deepcopy(resolver(plan))
    if existing is not None:
        overrides = existing.overrides(plan)
        for service in resolved["services"].values():
            settings = service.get("environment", {})
            if not isinstance(settings, dict):
                raise ValueError("ASC_INSTALL_RECIPE_COMPILATION_FAILED")
            settings = cast(dict[str, Any], settings)
            settings.update(
                {key: value for key, value in overrides.items() if key in settings}
            )
    recipe = control_model(resolved, plan, routes)
    if existing is not None:
        preserve(recipe, existing.public())
        preserve_networks(recipe, existing.public().get("source_networks", {}))
    if selected_images is not None:
        render_images(recipe, plan, selected_images)
    ui = ui_files(values, (ROOT / "ui/nginx.conf").read_text())
    bundles = {
        "ui-nginx": {
            "default.conf": frontend(plan, ui["nginx/default.conf"].decode()).encode()
        },
        "ui-public": {"runtime-config.json": ui["public/runtime-config.json"]},
        "observation-configuration": observation_files(
            plan,
            sender=json.loads((ROOT / "observability/sender.local.json").read_bytes()),
            prometheus=(ROOT / "observability/prometheus.yml").read_text(),
            rules=(ROOT / "observability/rules.yml").read_text(),
            dashboard=json.loads((ROOT / "observability/dashboard.json").read_bytes()),
        ),
    }
    files = {"control.compose.json": encode(recipe), "plan.json": encode(plan.public())}
    if existing is not None:
        files["existing-bindings.json"] = existing.document
        # This public immutable descriptor is needed after the old worker has
        # been removed. Do not recapture a running predecessor during cutover.
        files["model-release.json"] = existing.release
        bundles["model-release"] = {"qwen-review.json": existing.release}
    manifest = {
        name: hashlib.sha256(raw).hexdigest()
        for name, raw in sorted(
            {
                **files,
                **{
                    role + "/" + name: raw
                    for role, values in bundles.items()
                    for name, raw in values.items()
                },
            }.items()
        )
    }
    files["configuration-manifest.json"] = encode(manifest)
    return files, bundles


def preparation_plan(
    plan: Plan,
    helper_image: str,
    existing: ExistingBindings | None = None,
    selected_images: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Bind a migration phase to the exact old sources, not only a new-site plan."""
    value = {**plan.public(), "helper_image_digest": helper_image}
    if existing is not None:
        value["existing_bindings_digest"] = hashlib.sha256(
            existing.document
        ).hexdigest()
    if selected_images is not None:
        value["selected_images"] = selected_images
    return value


class Preparation:
    """Apply only generated configuration to this installation's own volumes."""

    def __init__(
        self,
        plan: Plan,
        docker: Docker,
        journal: Journal,
        helper_image: str,
        *,
        resolver: Resolver = resolve,
        existing: ExistingBindings | None = None,
        source_check: Callable[[], bool] | None = None,
        selected_images: dict[str, str] | None = None,
    ) -> None:
        if (
            docker.project != plan.control.project
            or docker.installation_id != plan.installation_id
            or journal.binding["installation_id"] != plan.installation_id
            or journal.binding["project"] != plan.control.project
            or journal.binding["role"] != "control"
        ):
            raise ValueError("ASC_INSTALL_PREPARATION_SCOPE_INVALID")
        if existing is not None and (
            source_check is None
            or journal.binding["plan_digest"]
            != hashlib.sha256(
                encode(preparation_plan(plan, helper_image, existing, selected_images))
            ).hexdigest()
        ):
            raise ValueError("ASC_INSTALL_PREPARATION_SOURCE_NOT_BOUND")
        if existing is None and source_check is not None:
            raise ValueError("ASC_INSTALL_PREPARATION_SOURCE_NOT_BOUND")
        if selected_images is not None and (
            selected_images.get("installer") != helper_image
            or journal.binding["plan_digest"]
            != hashlib.sha256(
                encode(preparation_plan(plan, helper_image, existing, selected_images))
            ).hexdigest()
        ):
            raise ValueError("ASC_INSTALL_IMAGE_SELECTION_NOT_BOUND")
        self.plan = plan
        self.docker = docker
        self.journal = journal
        self.helper_image = helper_image
        self.source_check = source_check
        self.source_networks = (
            None if existing is None else existing.public().get("source_networks", {})
        )
        self.files, self.bundles = artifacts(
            plan, resolver=resolver, existing=existing, selected_images=selected_images
        )
        self.destination = journal.root / "configuration"

    def material(self, action: str, role: str, files: dict[str, bytes]) -> bytes:
        payload = encode(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": self.plan.installation_id,
                "role": role,
                "files": {
                    name: base64.b64encode(raw).decode() for name, raw in files.items()
                },
            }
        )
        if (
            action == "seed"
            and role == "observation-configuration"
            and self.source_check is not None
        ):
            checked = json.loads(self.material("verify", role, files))
            if (
                isinstance(checked, dict)
                and cast(dict[str, Any], checked).get("ready") is True
            ):
                return b""
            return stage_generated(
                self.docker, self.journal.root, self.helper_image, payload
            )
        return self.docker.task(
            image_id=self.helper_image,
            module=HELPER,
            arguments=[action, "--root", TARGET],
            payload=payload,
            volumes=[
                (self.docker.resource_name(role), role, TARGET, action == "verify")
            ],
        )

    def verified(self) -> bool:
        if self.source_networks is not None:
            verify_networks(self.docker, self.source_networks)
        if self.source_check is not None and not self.source_check():
            return False
        if self.destination.is_symlink():
            raise ValueError("ASC_INSTALL_CONFIGURATION_CHANGED")
        if not self.destination.is_dir():
            return False
        if {path.name for path in self.destination.iterdir()} != set(self.files):
            return False
        if any(
            existing(self.destination / name, 0o600) != raw
            for name, raw in self.files.items()
        ):
            return False
        for role, internal, subnet in (
            ("access", False, self.plan.networks.access),
            ("telemetry", True, self.plan.networks.telemetry),
        ):
            name = self.docker.resource_name(role)
            if self.docker.inspect("network", name) is None:
                return False
            record = self.docker.require_owned("network", name, role)
            if not network_matches(record, internal=internal, subnet=subnet):
                return False
        for role, files in self.bundles.items():
            name = self.docker.resource_name(role)
            if self.docker.inspect("volume", name) is None:
                return False
            self.docker.require_owned("volume", name, role)
            value = json.loads(self.material("verify", role, files))
            if not isinstance(value, dict):
                return False
            if cast(dict[str, Any], value).get("ready") is not True:
                return False
        return self.source_check is None or self.source_check()

    def apply(self, _: str) -> None:
        if self.source_networks is not None:
            verify_networks(self.docker, self.source_networks)
        if self.source_check is not None and not self.source_check():
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        if self.destination.is_symlink():
            raise ValueError("ASC_INSTALL_CONFIGURATION_CHANGED")
        self.destination.mkdir(mode=0o700, exist_ok=True)
        if any(path.name not in self.files for path in self.destination.iterdir()):
            raise ValueError("ASC_INSTALL_CONFIGURATION_CHANGED")
        for name, raw in self.files.items():
            path = self.destination / name
            if path.exists():
                if existing(path, 0o600) != raw:
                    raise ValueError("ASC_INSTALL_CONFIGURATION_CHANGED")
            else:
                if path.is_symlink():
                    raise ValueError("ASC_INSTALL_CONFIGURATION_CHANGED")
                atomic(path, raw)
        self.docker.network("access", internal=False, subnet=self.plan.networks.access)
        self.docker.network(
            "telemetry", internal=True, subnet=self.plan.networks.telemetry
        )
        for role, files in self.bundles.items():
            name = self.docker.volume(role)
            self.docker.task(
                image_id=self.helper_image,
                module=HELPER,
                arguments=["initialize", "--root", TARGET, "--role", role],
                volumes=[(name, role, TARGET, False)],
                initialize_root=True,
            )
            self.material("seed", role, files)

    def run(self) -> None:
        """Reconcile first; never restore drift or implicitly start runtime roles."""
        self.journal.perform(
            "configuration", apply=self.apply, verify=self.verified, repeat_safe=True
        )
