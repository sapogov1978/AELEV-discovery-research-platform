"""Join container activation and the existing native recovery maintenance window."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_compose as compose_publication
import asc_host_egress_binding as egress_binding
import asc_host_egress_task as egress_task
import asc_host_model_observation as model_observation
import asc_host_model_transfer as model_transfer
import asc_host_native_preparation as native_preparation
from asc_host_recovery import RecoveryOperator, require, scope


def guard_networks(client: RecoveryOperator, receipt: dict[str, Any]) -> list[str]:
    """Reuse the exact predecessor API's reachability, not guessed host routes.

    The child still verifies the immutable prepared network projection before
    opening SQL. This host-side gate pins observed IDs and checks the public
    suspended receipt; it never changes a provider network or copies aliases.
    """
    code = "ASC_INSTALL_CONTROL_DATABASE_SCOPE_INVALID"

    def object_value(value: Any) -> dict[str, Any]:
        require(type(value) is dict, code)
        return cast(dict[str, Any], value)

    require(
        type(receipt.get("schema_version")) is int
        and receipt.get("schema_version") == 1
        and receipt.get("daemon_id") == client.daemon
        and type(receipt.get("targets")) is dict,
        code,
    )
    targets = cast(dict[str, Any], receipt["targets"])
    candidates: list[dict[str, Any]] = []
    for raw in targets.values():
        row = object_value(raw)
        target = object_value(row.get("expected"))
        if target.get("service") == "advance-screening-api":
            require(
                row.get("blocked") is True and row.get("code") == "OPERATOR_SUSPENDED",
                code,
            )
            candidates.append(target)
    require(len(candidates) == 1, code)
    expected = candidates[0]
    require(
        set(expected) == {"id", "image", "project", "service", "config_hash"}
        and expected.get("project") == client.project
        and isinstance(expected.get("id"), str)
        and re.fullmatch(r"[a-f0-9]{64}", expected["id"]) is not None
        and isinstance(expected.get("image"), str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", expected["image"]) is not None
        and isinstance(expected.get("config_hash"), str)
        and re.fullmatch(r"[a-f0-9]{64}", expected["config_hash"]) is not None,
        code,
    )

    def observe() -> tuple[dict[str, Any], dict[str, Any]]:
        value = object_value(
            json.loads(
                client.command(
                    "container", "inspect", expected["id"], "--format", "{{json .}}"
                )
            )
        )
        labels = value.get("Config", {}).get("Labels", {})
        require(
            value.get("Id") == expected["id"]
            and value.get("Image") == expected.get("image")
            and all(
                labels.get("com.docker.compose." + name) == expected.get(field)
                for name, field in (
                    ("project", "project"),
                    ("service", "service"),
                    ("config-hash", "config_hash"),
                )
            )
            and value.get("HostConfig", {}).get("NetworkMode") != "host",
            code,
        )
        networks = value.get("NetworkSettings", {}).get("Networks")
        require(type(networks) is dict and 1 <= len(networks) <= 32, code)
        return value, cast(dict[str, Any], networks)

    _, networks = observe()
    identifiers: list[str] = []
    for name, raw in sorted(networks.items()):
        endpoint = object_value(raw)
        require(
            isinstance(endpoint.get("NetworkID"), str)
            and re.fullmatch(r"[a-f0-9]{64}", endpoint["NetworkID"]) is not None,
            code,
        )
        network = json.loads(
            client.command(
                "network", "inspect", endpoint["NetworkID"], "--format", "{{json .}}"
            )
        )
        require(
            network.get("Id") == endpoint["NetworkID"]
            and network.get("Name") == name
            and network.get("Driver") == "bridge"
            and network.get("Scope") == "local"
            and network.get("Ingress") is False
            and network.get("ConfigOnly", False) is False,
            code,
        )
        if name != client.project + "_access":
            identifiers.append(endpoint["NetworkID"])
    require(
        len(identifiers) == len(set(identifiers)) and observe()[1] == networks, code
    )
    return identifiers


class ControlRecovery:
    def __init__(
        self, client: RecoveryOperator, installation_id: str, installer: str
    ) -> None:
        require(
            str(uuid.UUID(installation_id)) == installation_id
            and uuid.UUID(installation_id).int != 0
            and bool(re.fullmatch(r"sha256:[a-f0-9]{64}", installer)),
            "ASC_INSTALL_CONTROL_SCOPE_INVALID",
        )
        self.client, self.installation, self.image = client, installation_id, installer

    def stage(self, value: dict[str, Any]) -> dict[str, Any]:
        client = self.client
        volume = client.project + "_operator"
        owner = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": self.installation,
            "io.aelev.project": client.project,
        }
        daemon = client.command("info", "--format", "{{.ID}}").decode().strip()
        require(daemon == client.daemon, "ASC_INSTALL_CONTROL_DAEMON_CHANGED")
        info = json.loads(
            client.command("image", "inspect", self.image, "--format", "{{json .}}")
        )
        require(
            info.get("Id") == self.image
            and info.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.recovery-handoff")
            == "1",
            "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
        )
        if value.get("action") in {
            "deployment-prepare",
            "deployment-quiesce",
            "deployment-bootstrap-configuration",
            "deployment-bootstrap-prepare",
            "deployment-bootstrap-writers",
        }:
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.deployment-workflow")
                == "1"
                and info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.control-model-independent")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") in {
            "deployment-bootstrap-configuration",
            "deployment-bootstrap-prepare",
            "deployment-bootstrap-writers",
        }:
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.model-bootstrap")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "compute-prepare":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compute-bootstrap")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "compute-connect":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compute-binding")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "deployment-bootstrap-writers":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.training-writer-handover")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "retire-predecessors":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.predecessor-retirement")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "publication-prepare":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compose-publication")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "egress-binding-prepare":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.egress-binding")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        if value.get("action") == "deployment-egress-prepare":
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.egress-native-binding")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
        selected = json.loads(
            client.command("volume", "inspect", volume, "--format", "{{json .}}")
        )
        require(
            selected.get("Labels") == {**owner, "io.aelev.role": "operator"},
            "ASC_INSTALL_CONTROL_OPERATOR_VOLUME_INVALID",
        )
        raw = json.dumps(value, sort_keys=True).encode() + b"\n"
        require(len(raw) <= 524288, "ASC_INSTALL_CONTROL_REQUEST_TOO_LARGE")
        # A still-running parent owns the same durable volume/lease. Do not
        # discard or restart it merely because its original observer was lost.
        active = client.command(
            "container",
            "ls",
            "--filter",
            "label=io.aelev.role=control-coordinator",
            "--filter",
            "label=io.aelev.installation=" + self.installation,
            "--format",
            "{{.ID}}",
        )
        require(not active.strip(), "ASC_INSTALL_TASK_STILL_RUNNING")
        guarded = value.get("action") in {
            "deployment-quiesce",
            "deployment-bootstrap-writers",
        }
        network = "none"
        additional: list[str] = []
        if guarded:
            # Only the operator's SQL barrier reads the UID-10001 keystore.
            # Keep it read-only and do not change durable secret ownership.
            additional += ["--cap-add", "DAC_READ_SEARCH"]
            require(
                info.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.training-quiescence")
                == "1",
                "ASC_INSTALL_CONTROL_PROTOCOL_MISMATCH",
            )
            network = client.project + "_access"
            access = json.loads(
                client.command("network", "inspect", network, "--format", "{{json .}}")
            )
            database = client.project + "_database"
            credentials = json.loads(
                client.command("volume", "inspect", database, "--format", "{{json .}}")
            )
            require(
                access.get("Labels") == {**owner, "io.aelev.role": "access"}
                and access.get("Driver") == "bridge"
                and access.get("Internal") is False
                and credentials.get("Labels") == {**owner, "io.aelev.role": "database"}
                and credentials.get("Driver") == "local"
                and credentials.get("Scope") == "local"
                and credentials.get("Options") in (None, {}),
                "ASC_INSTALL_CONTROL_DATABASE_SCOPE_INVALID",
            )
            raw_aliases: Any = value["deployment"]["plan"].get(
                "host_gateway_aliases", []
            )
            require(
                type(raw_aliases) is list, "ASC_INSTALL_CONTROL_DATABASE_SCOPE_INVALID"
            )
            aliases = cast(list[Any], raw_aliases)
            require(
                len(aliases) <= 32
                and all(
                    isinstance(alias, str)
                    and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", alias)
                    for alias in aliases
                ),
                "ASC_INSTALL_CONTROL_DATABASE_SCOPE_INVALID",
            )
            for alias in cast(list[str], aliases):
                additional += ["--add-host", alias + ":host-gateway"]
            for identifier in guard_networks(client, value.get("receipt", {})):
                additional += ["--network", identifier]
            additional += [
                "--mount",
                "type=volume,source="
                + database
                + ",target=/run/secrets/database,readonly",
            ]
        command = [
            client.docker,
            "--host",
            client.endpoint,
            "run",
            "--rm",
            "-i",
            "--name",
            client.project + "-asc-control-" + uuid.uuid4().hex[:12],
            "--network",
            network,
            "--read-only",
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "256m",
            "--pids-limit",
            "128",
            "--tmpfs",
            "/tmp:size=64m,mode=1777",
            "--env",
            "DOCKER_HOST=unix:///var/run/docker.sock",
            "--env",
            "DOCKER_CONFIG=/tmp/docker-config",
            "--mount",
            "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
            "--mount",
            "type=volume,source=" + volume + ",target=/var/lib/aelev-installation",
            *additional,
        ]
        for key, item in sorted(
            {**owner, "io.aelev.role": "control-coordinator"}.items()
        ):
            command += ["--label", key + "=" + item]
        command += [
            "--entrypoint",
            "python",
            self.image,
            "-m",
            "advance_screening.installation_recovery_handoff",
            "--project",
            client.project,
            "--installation-id",
            self.installation,
            "--daemon-id",
            client.daemon,
        ]
        # No outer timeout may kill a live migration or release its ownership.
        parsed: Any = json.loads(client.runner(command, raw, None))
        require(type(parsed) is dict, "ASC_INSTALL_CONTROL_RECEIPT_INVALID")
        answer = cast(dict[str, Any], parsed)
        require(
            answer.get("owner") == "advance-screening"
            and type(answer.get("schema_version")) is int
            and answer["schema_version"] == 1
            and answer.get("installation_id") == self.installation,
            "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
        )
        return answer

    def run(
        self,
        document: dict[str, Any],
        *,
        recovery_image: str,
        state: Path,
        remove_predecessors: bool = False,
        compose_directory: Path | None = None,
    ) -> dict[str, Any]:
        client = self.client
        compose_publication.preflight(
            compose_directory, client.project, remove_predecessors
        )
        client.acquire(recovery_image)
        with artifacts.instance_lock(client.cache, "control-installation.lock"):
            return self.handoff(
                document,
                recovery_image=recovery_image,
                state=state,
                remove_predecessors=remove_predecessors,
                compose_directory=compose_directory,
            )

    def handoff(
        self,
        document: dict[str, Any],
        *,
        recovery_image: str,
        state: Path,
        remove_predecessors: bool = False,
        compose_directory: Path | None = None,
    ) -> dict[str, Any]:
        require(
            compose_directory is None or remove_predecessors,
            "ASC_INSTALL_COMPOSE_RETIREMENT_REQUIRED",
        )
        client = self.client
        value = {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "prepare",
            "activation": document,
        }
        prepared = self.stage(value)
        require(
            prepared.get("code") == "ASC_INSTALL_RECOVERY_HANDOFF_PREPARED",
            "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
        )
        requested = cast(dict[str, Any], prepared["request"])
        scope(requested, client.project, client.daemon)
        require(requested["action"] == "replace", "ASC_INSTALL_CONTROL_RECEIPT_INVALID")
        replaced = client.run(requested, image=recovery_image, state=state)
        # Read current public status after restoring the provider's timer;
        # never read its private journal or treat the first ACK as current.
        status = {
            "schema_version": 1,
            "daemon_id": client.daemon,
            "action": "status",
            "targets": [
                {"name": name, "expected": row["expected"]}
                for name, row in sorted(replaced["targets"].items())
            ],
        }
        fresh = client.run(status, image=recovery_image, state=state)
        result = self.stage({**value, "action": "confirm", "receipt": fresh})
        require(
            result.get("code") == "ASC_INSTALL_RECOVERY_HANDOFF_VERIFIED"
            and result.get("recovery_transferred") is True
            and result.get("installation_ready") is False
            and result.get("queue_resumed") is False,
            "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
        )
        if not remove_predecessors:
            return result
        retired = self.stage(
            {
                **value,
                "action": "retire-predecessors",
                "receipt": fresh,
                "allow_remove_stopped_predecessors": True,
            }
        )
        require(
            retired.get("code") == "ASC_INSTALL_PREDECESSORS_RETIRED_NOT_PUBLISHED"
            and retired.get("predecessors_removed") is True
            and retired.get("installation_ready") is False
            and retired.get("queue_resumed") is False,
            "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
        )
        if compose_directory is None:
            return retired
        fresh = client.run(status, image=recovery_image, state=state)
        exported = self.stage(
            {**value, "action": "publication-prepare", "receipt": fresh}
        )
        return compose_publication.install(
            exported, client, self.installation, compose_directory
        )

    def ensure_operator(self) -> None:
        client = self.client
        require(
            client.command("info", "--format", "{{.ID}}").decode().strip()
            == client.daemon,
            "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
        )
        volume = client.project + "_operator"
        labels = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.project": client.project,
            "io.aelev.installation": self.installation,
            "io.aelev.role": "operator",
        }
        try:
            raw = client.command("volume", "inspect", volume, "--format", "{{json .}}")
        except ValueError:
            existing = (
                client.command(
                    "volume",
                    "ls",
                    "--filter",
                    "name=" + volume,
                    "--format",
                    "{{.Name}}",
                )
                .decode()
                .splitlines()
            )
            require(
                volume not in existing, "ASC_INSTALL_CONTROL_OPERATOR_VOLUME_INVALID"
            )
            args = ["volume", "create", "--driver", "local"]
            for key, item in sorted(labels.items()):
                args += ["--label", key + "=" + item]
            client.command(*args, volume)
            raw = client.command("volume", "inspect", volume, "--format", "{{json .}}")
        metadata = json.loads(raw)
        require(
            metadata.get("Labels") == labels
            and metadata.get("Driver") == "local"
            and metadata.get("Scope") == "local"
            and metadata.get("Options") in (None, {}),
            "ASC_INSTALL_CONTROL_OPERATOR_VOLUME_INVALID",
        )

    def deploy(
        self,
        document: dict[str, Any],
        *,
        recovery_image: str,
        state: Path,
        remove_predecessors: bool = False,
        compose_directory: Path | None = None,
        native_root: Path | None = None,
        certificate_renewals: Path | None = None,
    ) -> dict[str, Any]:
        client = self.client
        require(
            type(document) is dict
            and set(document) - {"tls_issuers"}
            == {"owner", "schema_version", "plan", "restore_image"}
            and document.get("owner") == "advance-screening"
            and type(document.get("schema_version")) is int
            and document["schema_version"] == 1
            and isinstance(document.get("plan"), dict)
            and isinstance(document["plan"].get("control"), dict)
            and document["plan"].get("installation_id") == self.installation
            and document["plan"].get("control", {}).get("project") == client.project,
            "ASC_INSTALL_CONTROL_SCOPE_INVALID",
        )
        compose_publication.preflight(
            compose_directory, client.project, remove_predecessors
        )
        require(
            native_root is None
            or document["plan"].get("compute", {}).get("backend") == "metal",
            "ASC_INSTALL_CONTROL_NATIVE_BACKEND_INVALID",
        )
        if native_root is not None:
            native_preparation.ensure(
                native_root,
                document,
                client=client,
                installation=self.installation,
                installer_image=self.image,
            )
        client.acquire(recovery_image)
        certificate_delivery: dict[str, Any] = {}
        with artifacts.instance_lock(client.cache, "control-installation.lock"):
            self.ensure_operator()
            egress_operation, launchd = self.prepare_egress(document)
            value = {
                "owner": "advance-screening",
                "schema_version": 1,
                "action": "deployment-prepare",
                "deployment": document,
            }
            bootstrap_value: dict[str, Any] | None = None
            if native_root is not None:
                model_transfer.preflight(native_root, self.installation)
                configured = self.stage(
                    {**value, "action": "deployment-bootstrap-configuration"}
                )
                require(
                    configured.get("code")
                    == "ASC_INSTALL_DEPLOYMENT_BOOTSTRAP_CONFIGURATION_PREPARED",
                    "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
                )
                previous = model_transfer.source(native_root)
                observed = (
                    previous
                    if previous is not None
                    else model_observation.observe(native_root)
                )
                bootstrap_value = {
                    **value,
                    "action": "deployment-bootstrap-prepare",
                    "bootstrap": observed,
                }
            prepared = self.stage(bootstrap_value or value)
            require(
                prepared.get("code")
                in {
                    "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED",
                    "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED",
                    "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
                    "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED",
                },
                "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
            )
            if certificate_renewals is not None:
                from asc_host_certificate_tasks import configure

                certificate_delivery = configure(
                    client,
                    self.installation,
                    document["plan"]["images"]["runtime"],
                    certificate_renewals,
                )
            phase = egress_task.state(egress_operation)["phase"]
            if phase in {"PREPARED", "DISABLING", "DRAINING", "UNREGISTERING", "HELD"}:
                deadline = time.monotonic() + 120
                while True:
                    try:
                        if egress_task.hold(egress_operation, client, launchd)[
                            "timer_held"
                        ]:
                            break
                    except ValueError as error:
                        if (
                            str(error)
                            != "ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS"
                            or time.monotonic() >= deadline
                        ):
                            raise
                    require(
                        time.monotonic() < deadline,
                        "ASC_INSTALL_EGRESS_TASK_STILL_RUNNING",
                    )
                    time.sleep(0.5)
            if bootstrap_value is not None:
                assert native_root is not None
                if prepared.get("code") == "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED":
                    receipt = self.suspend(prepared, recovery_image, state)
                    prepared = self.stage(
                        {
                            **bootstrap_value,
                            "action": "deployment-bootstrap-writers",
                            "bootstrap": model_observation.observe(native_root),
                            "receipt": receipt,
                        }
                    )
                if (
                    prepared.get("code")
                    == "ASC_INSTALL_DEPLOYMENT_MODEL_HANDOVER_REQUIRED"
                ):
                    require(
                        type(prepared.get("writers")) is dict,
                        "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
                    )
                    model_transfer.transfer(
                        native_root,
                        self.installation,
                        model_transfer.configuration.sha(
                            model_transfer.configuration.encoded(document)
                        ),
                        prepared["writers"],
                        bootstrap_value["bootstrap"],
                    )
                else:
                    require(
                        prepared.get("code")
                        == "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED"
                        and model_transfer.started(native_root),
                        "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
                    )
                # Control activation verifies its own scope, not inference
                # readiness. A memory-blocked model must not strand the API
                # and trainer under the preliminary transfer hold. Neither
                # this gate nor activation admits the model connection.
                prepared = self.stage(value)
            if prepared.get("code") == "ASC_INSTALL_DEPLOYMENT_SUSPEND_REQUIRED":
                require(bootstrap_value is None, "ASC_INSTALL_CONTROL_RECEIPT_INVALID")
                receipt = self.suspend(prepared, recovery_image, state)
                prepared = self.stage(
                    {**value, "action": "deployment-quiesce", "receipt": receipt}
                )
            elif prepared.get("code") == "ASC_INSTALL_DEPLOYMENT_QUIESCE_REQUIRED":
                # The writers-only stop already consumed the public suspend.
                # A second request would fork its unchanged nine-role journal.
                require(
                    type(prepared.get("receipt")) is dict,
                    "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
                )
                prepared = self.stage(
                    {
                        **value,
                        "action": "deployment-quiesce",
                        "receipt": prepared["receipt"],
                    }
                )
            require(
                prepared.get("code") == "ASC_INSTALL_DEPLOYMENT_ACTIVATION_REQUIRED",
                "ASC_INSTALL_CONTROL_RECEIPT_INVALID",
            )
            result = self.handoff(
                cast(dict[str, Any], prepared["activation"]),
                recovery_image=recovery_image,
                state=state,
                remove_predecessors=remove_predecessors,
                compose_directory=compose_directory,
            )
            egress_task.activate(egress_operation, client, launchd)
        # The scheduled cycle may renew while the installation lock is held,
        # but delivery intentionally waits for that lock. Observe it outside.
        egress = egress_task.ready(egress_operation, client, launchd)
        return {
            **result,
            "egress_timer_active": egress["timer_active"],
            "egress_cycle_verified": egress["egress_cycle_verified"],
            **certificate_delivery,
        }

    def suspend(
        self, prepared: dict[str, Any], image: str, state: Path
    ) -> dict[str, Any]:
        requested = cast(dict[str, Any], prepared["request"])
        scope(requested, self.client.project, self.client.daemon)
        require(requested["action"] == "suspend", "ASC_INSTALL_CONTROL_RECEIPT_INVALID")
        return self.client.run(requested, image=image, state=state)

    def prepare_egress(
        self, document: dict[str, Any]
    ) -> tuple[Path, egress_task.Launchd]:
        client = self.client
        launchd = egress_task.Launchd()
        provider = document["plan"]["images"]["gateway_operator"]
        # Reject an old/non-pinned public reader before creating child effects.
        egress_binding.packages.acquire(client, self.installation, provider)
        public = self.stage(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "action": "deployment-egress-prepare",
                "deployment": document,
            }
        )
        deadline = time.monotonic() + 120
        while True:
            try:
                native = egress_binding.prepare(
                    public, client, self.installation, provider
                )
                generation = egress_task.digest(
                    json.dumps(native, sort_keys=True).encode()
                )
                path = (
                    client.cache
                    / ("egress-binding-" + self.installation)
                    / ("generation-" + generation)
                    / "binding.json"
                )
                return egress_task.prepare(path, client, launchd), launchd
            except ValueError as error:
                if (
                    str(error) != "ASC_INSTALL_EGRESS_OPERATOR_MUTATION_IN_PROGRESS"
                    or time.monotonic() >= deadline
                ):
                    raise
                # Retry only the same read/preparation, never a launchd action,
                # provider renewal, grant, or fresh deployment preparation.
                time.sleep(0.5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--installer", required=True)
    parser.add_argument("--recovery-image")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--deploy", action="store_true")
    mode.add_argument("--connect", action="store_true")
    parser.add_argument("--operation-id")
    parser.add_argument("--remove-predecessors", action="store_true")
    parser.add_argument("--compose-directory", type=Path)
    parser.add_argument("--native-root", type=Path)
    parser.add_argument("--telemetry-issuer-image")
    parser.add_argument("--telemetry-renewal-state", type=Path)
    parser.add_argument("--certificate-renewals", type=Path)
    args = parser.parse_args()
    try:
        artifacts.check_private(args.request)
        require(
            args.request.stat().st_size <= 262144,
            "ASC_INSTALL_CONTROL_REQUEST_TOO_LARGE",
        )
        document = json.loads(args.request.read_bytes())
        client = RecoveryOperator(
            endpoint=args.endpoint,
            daemon_id=args.daemon_id,
            project=args.project,
            cache=args.cache,
        )
        operator = ControlRecovery(client, args.installation_id, args.installer)
        if (
            args.telemetry_issuer_image is not None
            or args.telemetry_renewal_state is not None
        ):
            require(
                args.deploy
                and args.telemetry_issuer_image is not None
                and args.telemetry_renewal_state is not None
                and type(document) is dict,
                "ASC_INSTALL_TELEMETRY_ISSUERS_SCOPE_INVALID",
            )
            from asc_host_telemetry_issuers import collect

            issuers = collect(
                client, args.telemetry_issuer_image, args.telemetry_renewal_state
            )
            require(
                "tls_issuers" not in document or document["tls_issuers"] == issuers,
                "ASC_INSTALL_TELEMETRY_ISSUERS_INPUT_CHANGED",
            )
            document = {**document, "tls_issuers": issuers}
        require(
            args.native_root is None or args.deploy,
            "ASC_INSTALL_CONTROL_NATIVE_REQUIRES_DEPLOY",
        )
        require(
            args.certificate_renewals is None or args.deploy,
            "ASC_INSTALL_CERTIFICATE_TASK_REQUIRES_DEPLOY",
        )
        if args.connect:
            if "action" not in document:
                from asc_host_container_compute import request as compute_request

                original = compute_request(args.request)
                document = {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "action": "compute-connect",
                    "plan": original["plan"],
                }
            if args.operation_id is not None:
                require(
                    "operation_id" not in document
                    or document["operation_id"] == args.operation_id,
                    "ASC_INSTALL_CONTROL_CONNECT_SCOPE_INVALID",
                )
                document = {**document, "operation_id": args.operation_id}
            require(
                document.get("action") == "compute-connect"
                and not args.remove_predecessors
                and args.compose_directory is None
                and args.recovery_image is None
                and args.state is None,
                "ASC_INSTALL_CONTROL_CONNECT_SCOPE_INVALID",
            )
            result = operator.stage(document)
        else:
            require(
                args.operation_id is None, "ASC_INSTALL_CONTROL_CONNECT_SCOPE_INVALID"
            )
            if args.recovery_image is None or args.state is None:
                raise ValueError("ASC_INSTALL_CONTROL_RECOVERY_PARAMETERS_REQUIRED")
            action = operator.deploy if args.deploy else operator.run
            options: dict[str, Any] = {}
            if args.native_root is not None:
                options["native_root"] = args.native_root
            if args.certificate_renewals is not None:
                options["certificate_renewals"] = args.certificate_renewals
            result = action(
                document,
                recovery_image=args.recovery_image,
                state=args.state,
                remove_predecessors=args.remove_predecessors,
                compose_directory=args.compose_directory,
                **options,
            )
    except (OSError, ValueError, KeyError, TypeError) as error:
        code = str(error)
        if (
            re.fullmatch(r"(?:ASC_INSTALL|ASC_NATIVE|RECOVERY)_[A-Z0-9_]{1,96}", code)
            is None
        ):
            code = "ASC_INSTALL_CONTROL_OPERATION_UNCONFIRMED"
        sys.stderr.write(json.dumps({"code": code}) + "\n")
        raise SystemExit(1) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
