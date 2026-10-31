"""Journaled rename/create/first-start of one exact paused installation release."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import installation_container_api as api
from .events import object_value
from .installation_docker import Docker
from .installation_handover import DISABLED, preserve
from .installation_inventory import container
from .installation_journal import Journal
from .installation_material import existing
from .installation_networks import EXTENSION, identifiers
from .installation_networks import verify as verify_networks
from .installation_scope import ROLES
from .installation_state import ROLES as STATE_ROLES
from .installation_state import metadata
from .json_codec import encode

START_ORDER = (
    "telemetry-sender",
    "api",
    "outbox",
    "durable-delivery",
    "consumer",
    "worker",
    "trainer",
    "status-publisher",
    "ui",
)


class Lifecycle:
    """Retain every stopped predecessor; this never transfers recovery budgets."""

    def __init__(
        self,
        docker: Docker,
        root: Path,
        daemon_id: str,
        generation: str,
        recipe: dict[str, Any],
        stopped: dict[str, Any],
        state_volumes: dict[str, Any],
    ) -> None:
        if (
            re.fullmatch(r"[a-f0-9]{64}", generation) is None
            or set(stopped) != ROLES
            or set(state_volumes) != set(STATE_ROLES)
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_SCOPE_INVALID")
        self.docker, self.root, self.daemon = docker, root, daemon_id
        self.generation, self.recipe = generation, recipe
        self.stopped, self.volumes = stopped, state_volumes
        self.path = root / "runtime.compose.json"
        self.sha256 = hashlib.sha256(encode(recipe)).hexdigest()
        self.hashes: dict[str, str] = {}
        self.budgets: dict[str, Any] = {}
        for role in ROLES:
            service = self.service(role)
            if (
                stopped[role].get("role") != role
                or re.fullmatch(r"[a-f0-9]{64}", stopped[role].get("config_hash", ""))
                is None
                or stopped[role].get("restart_policy") != DISABLED
                or service.get("read_only") is not True
                or service.get("restart") != "no"
                or service.get("container_name")
                != stopped[role]["name"].removeprefix("/")
                or not isinstance(service.get("image"), str)
                or re.fullmatch(r"sha256:[a-f0-9]{64}", service["image"]) is None
                or service.get("labels")
                != {
                    **docker.labels("advance-screening-" + role),
                    "io.aelev.deployment": generation,
                }
                or service.get("privileged")
                or service.get("network_mode") == "host"
            ):
                raise ValueError("ASC_INSTALL_ACTIVATION_RECIPE_INVALID")

    def service(self, role: str) -> dict[str, Any]:
        if role not in ROLES:
            raise ValueError("ASC_INSTALL_ACTIVATION_ROLE_INVALID")
        return object_value(self.recipe["services"]["advance-screening-" + role])

    def check_recipe(self) -> None:
        if hashlib.sha256(existing(self.path, 0o600)).hexdigest() != self.sha256:
            raise ValueError("ASC_INSTALL_ACTIVATION_RECIPE_CHANGED")
        if self.docker.json("info", "--format", "{{json .}}").get("ID") != self.daemon:
            raise ValueError("ASC_INSTALL_ACTIVATION_DAEMON_CHANGED")
        if EXTENSION in self.recipe:
            verify_networks(self.docker, object_value(self.recipe[EXTENSION]))

    def journal(self, role: str, operation: str, *, read_only: bool = False) -> Journal:
        self.service(role)
        if operation not in {"predecessor", "replacement", "retirement"}:
            raise ValueError("ASC_INSTALL_ACTIVATION_OPERATION_INVALID")
        return Journal(
            self.root / role / operation,
            installation_id=self.docker.installation_id,
            role="control",
            project=self.docker.project,
            daemon_id=self.daemon,
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "operation": "activate-" + operation,
                "generation": self.generation,
                "recipe_sha256": self.sha256,
                "predecessor": self.stopped[role],
            },
            read_only=read_only,
        )

    def predecessor_or_removed(self, role: str) -> dict[str, Any] | None:
        if (
            self.docker.inspect("container", self.stopped[role]["container_id"])
            is not None
        ):
            return self.predecessor(role)
        from .installation_retirement import removed

        removed(self, role)
        return None

    def retired_name(self, role: str) -> str:
        name = self.stopped[role]["name"].removeprefix("/")
        retired = name + "-asc-retired-" + self.generation[:16]
        if len(retired) > 253:
            raise ValueError("ASC_INSTALL_ACTIVATION_NAME_TOO_LONG")
        return retired

    def predecessor(self, role: str) -> dict[str, Any]:
        old = self.stopped[role]
        raw = self.docker.inspect("container", old["container_id"])
        if raw is None:
            raise ValueError("ASC_INSTALL_ACTIVATION_PREDECESSOR_MISSING")
        proof = {key: old[key] for key in ("role", "container_id", "image_id")}
        current = container(raw, proof, self.docker.project, stopped=True)
        wanted = {
            key: value
            for key, value in old.items()
            if key not in {"finished_at", "config_hash"}
        }
        wanted["name"] = current["name"]
        if (
            current != wanted
            or raw["Config"]["Labels"].get("com.docker.compose.config-hash")
            != old["config_hash"]
            or raw["State"].get("FinishedAt") != old["finished_at"]
            or current["name"].removeprefix("/")
            not in {
                old["name"].removeprefix("/"),
                self.retired_name(role),
            }
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_PREDECESSOR_CHANGED")
        return raw

    def replacement(self, role: str, journal: Journal) -> dict[str, Any] | None:
        service = self.service(role)
        raw = self.docker.inspect("container", service["container_name"])
        if raw is None:
            return None
        if raw.get("Id") == self.stopped[role]["container_id"] and not any(
            r["phase"] == "configuration" for r in journal.records
        ):
            self.predecessor(role)
            return None
        if not any(r["phase"] == "configuration" for r in journal.records):
            raise ValueError("ASC_INSTALL_ACTIVATION_UNOWNED_REPLACEMENT")
        if role not in self.hashes:
            line = self.docker.recipe_hash(self.path, role).decode().strip()
            match = re.fullmatch(
                r"advance-screening-" + role + r" ([a-f0-9]{64})", line
            )
            if match is None:
                raise ValueError("ASC_INSTALL_ACTIVATION_CONFIG_HASH_INVALID")
            self.hashes[role] = match[1]
        config, host, state = raw["Config"], raw["HostConfig"], raw["State"]
        labels = object_value(config.get("Labels") or {})
        image = self.docker.inspect("image", service["image"])
        if image is None:
            raise ValueError("ASC_INSTALL_ACTIVATION_IMAGE_UNAVAILABLE")
        base = image["Config"]
        base_environment: list[str] = base.get("Env") or []
        settings: dict[str, str] = dict(item.split("=", 1) for item in base_environment)
        settings.update(object_value(service.get("environment") or {}))
        env: list[str] = config.get("Env") or []
        actual: dict[str, str] = dict(item.split("=", 1) for item in env)
        mounts = sorted(
            [
                (m["Type"], m.get("Name"), m["Destination"], not m["RW"])
                for m in raw["Mounts"]
            ],
            key=lambda m: m[2],
        )
        expected_mounts = sorted(
            [
                (
                    "volume",
                    self.recipe["volumes"][m["source"]]["name"],
                    m["target"],
                    m.get("read_only", False),
                )
                for m in service.get("volumes", [])
            ],
            key=lambda m: m[2],
        )
        networks = {
            self.recipe["networks"][name]["name"]
            for name in service.get("networks", {})
        }
        actual_endpoints = object_value(
            raw.get("NetworkSettings", {}).get("Networks", {})
        )
        actual_networks = set(actual_endpoints)
        for name, network_id in identifiers(self.recipe, role).items():
            if actual_endpoints.get(name, {}).get("NetworkID") != network_id:
                raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")
        if not networks:
            networks = {"none"}
        ports = api.ports(service)
        expected_subpaths = {
            m["target"]: m["volume"]["subpath"]
            for m in service.get("volumes", [])
            if m.get("volume", {}).get("subpath")
        }
        actual_subpaths = {
            m["Target"]: m["VolumeOptions"]["Subpath"]
            for m in host.get("Mounts", [])
            if m.get("VolumeOptions", {}).get("Subpath")
        }
        spec = api.specification(
            service,
            self.recipe,
            labels={
                **service["labels"],
                "com.docker.compose.service": "advance-screening-" + role,
            },
        )
        host_changed = any(
            (host.get(key) or {} if key == "Tmpfs" else host.get(key)) != value
            for key, value in spec["HostConfig"].items()
            if key not in {"Mounts", "NetworkMode", "PortBindings", "RestartPolicy"}
        )
        health_changed = any(
            config.get("Healthcheck", {}).get(k) != v
            for k, v in spec.get("Healthcheck", {}).items()
        )
        if (
            not isinstance(raw.get("Id"), str)
            or re.fullmatch(r"[a-f0-9]{64}", raw["Id"]) is None
            or raw["Id"] == self.stopped[role]["container_id"]
            or raw.get("Name") != "/" + service["container_name"]
            or raw.get("Image") != service["image"]
            or any(labels.get(k) != v for k, v in service["labels"].items())
            or labels.get("com.docker.compose.project") != self.docker.project
            or labels.get("com.docker.compose.service") != "advance-screening-" + role
            or labels.get("com.docker.compose.config-hash") != self.hashes[role]
            or labels.get("com.docker.compose.oneoff", "false").lower() != "false"
            or host.get("ReadonlyRootfs") is not True
            or host.get("Privileged") is not False
            or host.get("NetworkMode") == "host"
            or host.get("RestartPolicy")
            not in self.budgets.get(role, {"policies": [DISABLED]})["policies"]
            or type(raw.get("RestartCount")) is not int
            or raw["RestartCount"] < 0
            or self.budgets.get(role, {"native_count": 0})["native_count"] is not None
            and raw["RestartCount"]
            != self.budgets.get(role, {"native_count": 0})["native_count"]
            or state.get("Paused") is not False
            or state.get("Restarting") is not False
            or state.get("OOMKilled") is not False
            or config.get("User", "") != spec.get("User", base.get("User", ""))
            or (config.get("Entrypoint") or [])
            != (spec.get("Entrypoint", base.get("Entrypoint")) or [])
            or (config.get("Cmd") or []) != (spec.get("Cmd", base.get("Cmd")) or [])
            or len(env) != len(actual)
            or actual != settings
            or mounts != expected_mounts
            or actual_networks != networks
            or host_changed
            or health_changed
            or host.get("CapAdd")
            or actual_subpaths != expected_subpaths
            or (host.get("PortBindings") or {}) != ports
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_CHANGED")
        proof = {
            "container_id": raw["Id"],
            "image": raw["Image"],
            "created_at": raw["Created"],
            "config_hash": self.hashes[role],
        }
        preserve(journal.root / "created.json", proof)
        return raw

    def volumes_exclusive(self) -> None:
        for role, value in self.volumes.items():
            current = self.docker.inspect("volume", value["name"])
            if current is None or metadata(
                current,
                value["name"],
                role,
                self.docker.installation_id,
                self.docker.project,
            ) != {
                k: value[k] for k in ("name", "driver", "scope", "created_at", "labels")
            }:
                raise ValueError("ASC_INSTALL_ACTIVATION_STATE_VOLUME_CHANGED")
            source_role = STATE_ROLES[role][0]
            old = self.predecessor_or_removed(source_role)
            expected: set[str] = set() if old is None else {old["Id"]}
            journal = self.journal(source_role, "replacement")
            with journal.exclusive():
                new = self.replacement(source_role, journal)
            if new is not None:
                expected.add(new["Id"])
            if set(self.docker.volume_consumers(value["name"])) != expected:
                raise ValueError("ASC_INSTALL_ACTIVATION_STATE_VOLUME_SHARED")

    def phase(
        self,
        journal: Journal,
        phase: str,
        apply: Callable[[str], None],
        verify: Callable[[], bool],
    ) -> None:
        with journal.exclusive():
            intents = sum(
                r["phase"] == phase and r["result"] == "INTENT" for r in journal.records
            )
            last = next(
                (r for r in reversed(journal.records) if r["phase"] == phase), None
            )
            if (
                intents >= 3
                and last
                and last["result"] not in {"COMPLETE", "DRIFT"}
                and not verify()
            ):
                raise ValueError("ASC_INSTALL_ACTIVATION_ATTEMPTS_EXHAUSTED")
            journal.perform(phase, apply=apply, verify=verify, repeat_safe=True)

    def retire(self, role: str) -> None:
        journal = self.journal(role, "predecessor")

        def verify() -> bool:
            raw = self.predecessor(role)
            if raw["Name"] == "/" + self.retired_name(role):
                if not journal.records:
                    raise ValueError("ASC_INSTALL_ACTIVATION_UNOWNED_RENAME")
                return True
            return False

        def apply(_: str) -> None:
            self.check_recipe()
            self.predecessor(role)
            if self.docker.inspect("container", self.retired_name(role)) is not None:
                raise ValueError("ASC_INSTALL_ACTIVATION_RETIRED_NAME_OCCUPIED")
            self.docker.rename_predecessor(self.stopped[role], self.generation)

        self.phase(journal, "runtime", apply, verify)

    def create(self, role: str) -> None:
        journal = self.journal(role, "replacement")

        def verify() -> bool:
            return self.replacement(role, journal) is not None

        def apply(_: str) -> None:
            service = self.service(role)
            image = self.docker.inspect("image", service["image"])
            if image is None:
                raise ValueError("ASC_INSTALL_ACTIVATION_IMAGE_UNAVAILABLE")
            destinations = {m["target"] for m in service.get("volumes", [])}
            destinations.update(
                str(item).split(":", 1)[0] for item in service.get("tmpfs", [])
            )
            if not set(image.get("Config", {}).get("Volumes") or {}) <= destinations:
                raise ValueError("ASC_INSTALL_ACTIVATION_ANONYMOUS_VOLUME_FORBIDDEN")
            self.check_recipe()
            if role not in self.hashes:
                line = self.docker.recipe_hash(self.path, role).decode().strip()
                match = re.fullmatch(
                    r"advance-screening-" + role + r" ([a-f0-9]{64})", line
                )
                if match is None:
                    raise ValueError("ASC_INSTALL_ACTIVATION_CONFIG_HASH_INVALID")
                self.hashes[role] = match[1]
            # Compose discovers containers by service labels, not names. A
            # renamed predecessor must not be silently adopted/recreated.
            labels = {
                **service["labels"],
                "com.docker.compose.project": self.docker.project,
                "com.docker.compose.service": "advance-screening-" + role,
                "com.docker.compose.config-hash": self.hashes[role],
                "com.docker.compose.oneoff": "False",
                "com.docker.compose.container-number": "1",
                "com.docker.compose.image": service["image"],
                "com.docker.compose.project.config_files": str(self.path),
                "com.docker.compose.project.working_dir": str(self.root),
            }
            specification = api.specification(service, self.recipe, labels=labels)
            networks = identifiers(self.recipe, role)
            endpoints = specification["NetworkingConfig"]["EndpointsConfig"]
            for name, network_id in networks.items():
                if name not in endpoints:
                    raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")
                endpoints[name]["NetworkID"] = network_id
            if networks and set(endpoints) != set(networks):
                raise ValueError("ASC_INSTALL_SOURCE_NETWORK_CHANGED")
            for mount in specification["HostConfig"]["Mounts"]:
                if self.docker.inspect("volume", mount["Source"]) is None:
                    # The already-approved local PLAINTEXT profile has no Kafka
                    # TLS bundle to migrate, but its readonly mount still exists.
                    settings = service.get("environment", {})
                    if not (
                        role in {"consumer", "outbox", "durable-delivery"}
                        and settings.get("AELEV_ASC_ENVIRONMENT") == "local"
                        and settings.get("AELEV_ASC_KAFKA_SECURITY_PROTOCOL")
                        == "PLAINTEXT"
                        and mount
                        == {
                            "Type": "volume",
                            "Source": self.docker.resource_name("kafka"),
                            "Target": "/run/secrets/kafka",
                            "ReadOnly": True,
                            "VolumeOptions": {"NoCopy": True},
                        }
                    ):
                        raise ValueError("ASC_INSTALL_ACTIVATION_VOLUME_MISSING")
                    self.docker.volume("kafka")
            for network in specification["NetworkingConfig"]["EndpointsConfig"]:
                if self.docker.inspect("network", network) is None:
                    raise ValueError("ASC_INSTALL_ACTIVATION_NETWORK_MISSING")
            api.create(
                service["container_name"],
                specification,
                self.docker.project,
                self.docker.installation_id,
                preserved_networks=networks,
            )

        self.phase(journal, "configuration", apply, verify)

    def start(self, role: str) -> None:
        journal = self.journal(role, "replacement")

        def verify() -> bool:
            raw = self.replacement(role, journal)
            if raw is None:
                raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_MISSING")
            if raw["State"].get("Status") == "created":
                return False
            deadline = time.monotonic() + 120
            while True:
                if raw["State"].get("Running") is not True:
                    raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_STOPPED")
                if raw["State"].get("Health", {}).get("Status") == "healthy":
                    preserve(
                        journal.root / "started.json",
                        {
                            "container_id": raw["Id"],
                            "started_at": raw["State"]["StartedAt"],
                        },
                    )
                    return True
                if time.monotonic() >= deadline:
                    raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_NOT_READY")
                time.sleep(1)
                raw = self.replacement(role, journal)
                if raw is None:
                    raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_MISSING")

        def apply(_: str) -> None:
            self.check_recipe()
            raw = self.replacement(role, journal)
            if raw is None or raw["State"].get("Status") != "created":
                raise ValueError("ASC_INSTALL_ACTIVATION_FIRST_START_UNCONFIRMED")
            self.docker.first_start(
                raw["Id"], role, self.service(role)["image"], self.generation
            )

        self.phase(journal, "runtime", apply, verify)

    def run(self, before_start: Callable[[str], None]) -> dict[str, Any]:
        if self.budgets:
            raise ValueError("ASC_INSTALL_ACTIVATION_BUDGET_VERIFICATION_ONLY")
        self.check_recipe()
        for role in ROLES:
            self.predecessor(role)
            self.retired_name(role)
        self.volumes_exclusive()
        for role in sorted(ROLES):
            self.retire(role)
        for role in sorted(ROLES):
            self.volumes_exclusive()
            self.create(role)
        started = False
        for role in ROLES:
            journal = self.journal(role, "replacement")
            with journal.exclusive():
                raw = self.replacement(role, journal)
                if raw is None:
                    raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_MISSING")
                started = started or raw["State"].get("Status") != "created"
        before_start("running" if started else "quiesced")
        for role in START_ORDER:
            self.volumes_exclusive()
            self.start(role)
        self.volumes_exclusive()
        return self.roles()

    def roles(self) -> dict[str, Any]:
        return {
            role: {
                "previous_id": self.stopped[role]["container_id"],
                "previous_name": self.retired_name(role),
                "name": self.service(role)["container_name"],
                "image": self.service(role)["image"],
                "container_id": json.loads(
                    existing(
                        self.journal(role, "replacement").root / "created.json", 0o600
                    )
                )["container_id"],
            }
            for role in sorted(ROLES)
        }

    def verified(self, budgets: dict[str, Any]) -> dict[str, Any]:
        """Observe a completed release around public replace; never dispatch."""
        if set(budgets) != ROLES:
            raise ValueError("ASC_INSTALL_ACTIVATION_BUDGET_SCOPE_INVALID")
        for value in budgets.values():
            if (
                set(value) != {"policies", "native_count", "allow_restarted"}
                or type(value["allow_restarted"]) is not bool
                or not isinstance(value["policies"], list)
                or not value["policies"]
                or value["native_count"] is not None
                and (
                    type(value["native_count"]) is not int or value["native_count"] < 0
                )
                or any(
                    set(policy) != {"Name", "MaximumRetryCount"}
                    or type(policy["MaximumRetryCount"]) is not int
                    or policy != DISABLED
                    and not (
                        policy["Name"] == "on-failure"
                        and 1 <= policy["MaximumRetryCount"] <= 3
                    )
                    for policy in value["policies"]
                )
            ):
                raise ValueError("ASC_INSTALL_ACTIVATION_BUDGET_SCOPE_INVALID")
        self.budgets = budgets
        self.check_recipe()
        for role in sorted(ROLES):
            old = self.predecessor_or_removed(role)
            if old is not None and old["Name"].removeprefix("/") != self.retired_name(
                role
            ):
                raise ValueError("ASC_INSTALL_ACTIVATION_PREDECESSOR_CHANGED")
            journal = self.journal(role, "replacement")
            with journal.exclusive():
                for phase in ("configuration", "runtime"):
                    latest = next(
                        (r for r in reversed(journal.records) if r["phase"] == phase),
                        None,
                    )
                    if latest is None or latest["result"] != "COMPLETE":
                        raise ValueError("ASC_INSTALL_ACTIVATION_NOT_COMPLETE")
                started = object_value(
                    json.loads(existing(journal.root / "started.json", 0o600))
                )
                raw = self.replacement(role, journal)
                if (
                    raw is None
                    or raw["State"].get("Running") is not True
                    or raw["State"].get("Health", {}).get("Status") != "healthy"
                    or started["container_id"] != raw["Id"]
                    or raw["RestartCount"] == 0
                    and not budgets[role]["allow_restarted"]
                    and started["started_at"] != raw["State"]["StartedAt"]
                ):
                    raise ValueError("ASC_INSTALL_ACTIVATION_REPLACEMENT_NOT_READY")
        self.volumes_exclusive()
        return self.roles()
