"""Operator-only Docker access restricted to an exact installation scope."""

from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from .installation_plan import Plan

OWNER = "advance-screening"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,511}")
LIMIT = 4 * 1024 * 1024
Executor = Callable[[Sequence[str], bytes | None], bytes]


def image_reference(value: str) -> str:
    """Permit an image name, never credentials disguised as a reference."""
    if IMAGE.fullmatch(value) is None or (
        "@" in value
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[a-f0-9]{64}", value)
        is None
    ):
        raise ValueError("ASC_INSTALL_IMAGE_REFERENCE_INVALID")
    return value


def private_subnet(value: str) -> str:
    """Accept only a small, explicitly selected RFC1918 installation subnet."""
    try:
        subnet = ipaddress.ip_network(value, strict=True)
    except ValueError:
        raise ValueError("ASC_INSTALL_NETWORK_SUBNET_INVALID") from None
    if (
        not isinstance(subnet, ipaddress.IPv4Network)
        or not 24 <= subnet.prefixlen <= 29
        or not any(
            subnet.subnet_of(ipaddress.IPv4Network(private))
            for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
    ):
        raise ValueError("ASC_INSTALL_NETWORK_SUBNET_INVALID")
    return str(subnet)


def network_matches(
    record: dict[str, Any], *, internal: bool, subnet: str | None = None
) -> bool:
    """Verify the same bounded network topology before and after an action."""
    if record.get("Driver") != "bridge" or record.get("Internal") is not internal:
        return False
    if subnet is None:
        return True
    ipam = record.get("IPAM")
    if not isinstance(ipam, dict):
        return False
    configuration = cast(dict[str, Any], ipam).get("Config")
    if not isinstance(configuration, list):
        return False
    configuration = cast(list[Any], configuration)
    if len(configuration) != 1:
        return False
    member = configuration[0]
    return (
        isinstance(member, dict)
        and cast(dict[str, Any], member).get("Subnet") == subnet
    )


def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
    """Never inherit a remote Docker context or publish captured provider stderr."""
    backup = (
        bool(arguments)
        and arguments[0] == "run"
        and any(
            module in arguments
            for module in (
                "advance_screening.installation_backup",
                "advance_screening.installation_state_archive",
                "advance_screening.installation_egress_delivery",
                "advance_screening.installation_sso",
                "advance_screening.compute_bootstrap",
            )
        )
    )
    restore = (
        bool(arguments)
        and arguments[0] == "run"
        and "advance_screening.installation_restore" in arguments
    )
    read_probe = (
        bool(arguments)
        and arguments[0] in {"run", "compose"}
        and "run" in arguments
        and "advance_screening.installation_activation_probe" in arguments
    )
    try:
        result = subprocess.run(
            ["docker", "--host", "unix:///var/run/docker.sock", *arguments],
            input=payload,
            capture_output=True,
            check=False,
            # The read-only activation probe owns a 600-second total budget.
            # Its observer must not discard a still-running bounded audit.
            timeout=1260 if restore else 660 if backup or read_probe else 180,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("ASC_INSTALL_DOCKER_DEADLINE") from None
    except OSError:
        raise ValueError("ASC_INSTALL_DOCKER_UNAVAILABLE") from None
    if result.returncode or len(result.stdout) > LIMIT or len(result.stderr) > LIMIT:
        if b"all predefined address pools have been fully subnetted" in result.stderr:
            raise ValueError("ASC_INSTALL_NETWORK_POOL_EXHAUSTED")
        if "aelev_spire.installation" in arguments and result.returncode:
            # Never forward native stderr, only the provider's closed safe code.
            for line in reversed(result.stderr.splitlines()):
                try:
                    diagnostic = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(diagnostic, dict):
                    diagnostic = cast(dict[str, Any], diagnostic)
                    if set(diagnostic) == {"code"}:
                        code = diagnostic["code"]
                        if isinstance(code, str) and re.fullmatch(
                            r"SPIRE_[A-Z0-9_]{1,72}", code
                        ):
                            raise ValueError("ASC_INSTALL_" + code)
        if (
            (
                restore
                or any(
                    module in arguments
                    for module in (
                        "advance_screening.installation_identity_check",
                        "advance_screening.installation_backup",
                        "advance_screening.installation_spire",
                        "advance_screening.installation_activation_probe",
                        "advance_screening.installation_sso",
                        "advance_screening.installation_material",
                        "advance_screening.installation_migration_material",
                        "advance_screening.installation_egress_staging",
                        "advance_screening.installation_tls_staging",
                        "advance_screening.installation_compute_connection",
                    )
                )
            )
            and result.returncode
            and len(result.stderr) <= 4096
        ):
            for line in reversed(result.stderr.splitlines()):
                try:
                    diagnostic = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(diagnostic, dict):
                    diagnostic = cast(dict[str, Any], diagnostic)
                    code = diagnostic.get("code")
                    if (
                        set(diagnostic) == {"code"}
                        and isinstance(code, str)
                        and re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code)
                    ):
                        raise ValueError(code)
        raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
    return result.stdout


class Docker:
    """No daemon-wide discovery, cleanup, restart, exec or arbitrary host commands."""

    def __init__(
        self,
        project: str,
        installation_id: str,
        daemon_id: str,
        *,
        executor: Executor = execute,
    ) -> None:
        if (
            NAME.fullmatch(project) is None
            or str(uuid.UUID(installation_id)) != installation_id
            or uuid.UUID(installation_id).int == 0
        ):
            raise ValueError("ASC_INSTALL_DOCKER_SCOPE_INVALID")
        self.project = project
        self.installation_id = installation_id
        self.daemon_id = daemon_id
        self._execute = executor
        info = self.json("info", "--format", "{{json .}}")
        if info.get("ID") != daemon_id or info.get("OSType") != "linux":
            raise ValueError("ASC_INSTALL_DOCKER_DAEMON_MISMATCH")

    def json(self, *arguments: str) -> dict[str, Any]:
        value = json.loads(self._execute(arguments, None))
        if not isinstance(value, dict):
            raise ValueError("ASC_INSTALL_DOCKER_RESPONSE_INVALID")
        return cast(dict[str, Any], value)

    def labels(self, role: str) -> dict[str, str]:
        if NAME.fullmatch(role) is None:
            raise ValueError("ASC_INSTALL_DOCKER_ROLE_INVALID")
        return {
            "io.aelev.owner": OWNER,
            "io.aelev.installation": self.installation_id,
            "io.aelev.project": self.project,
            "io.aelev.role": role,
        }

    def peer(self, project: str) -> Docker:
        """Another same-daemon part of this owner installation, never a provider."""
        return Docker(
            project, self.installation_id, self.daemon_id, executor=self._execute
        )

    def compute_recipe_hash(self, recipe: Path) -> bytes:
        if not recipe.is_absolute() or recipe.name != "compute.compose.json":
            raise ValueError("ASC_INSTALL_COMPUTE_RECIPE_INVALID")
        return self._execute(
            [
                "compose",
                "--project-name",
                self.project,
                "--env-file",
                "/dev/null",
                "-f",
                str(recipe),
                "config",
                "--hash",
                "advance-screening-compute-runtime",
            ],
            None,
        )

    def predecessor_id(self, role: str) -> str:
        """Discover one exact role only inside the explicitly selected project."""
        from .installation_scope import ROLES

        if role not in ROLES:
            raise ValueError("ASC_INSTALL_INVENTORY_TARGETS_INVALID")
        values = (
            self._execute(
                (
                    "container",
                    "ls",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=" + self.project,
                    "--filter",
                    "label=com.docker.compose.service=advance-screening-" + role,
                    "--format",
                    "{{.ID}}",
                ),
                None,
            )
            .decode()
            .splitlines()
        )
        if len(values) != 1 or re.fullmatch(r"[a-f0-9]{64}", values[0]) is None:
            raise ValueError("ASC_INSTALL_INVENTORY_ROLE_AMBIGUOUS")
        return values[0]

    def stop_predecessor(self, snapshot: dict[str, Any]) -> None:
        """Stop only a proven same-generation predecessor with recovery suspended."""
        from .installation_inventory import container
        from .installation_scope import ROLES

        if (
            snapshot.get("role") not in ROLES
            or re.fullmatch(r"[a-f0-9]{64}", snapshot.get("container_id", "")) is None
            or snapshot.get("restart_policy") != {"Name": "no", "MaximumRetryCount": 0}
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_STOP_SCOPE_INVALID")
        target = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        current = self.inspect("container", snapshot["container_id"])
        if current is None or container(current, target, self.project) != snapshot:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        # Docker uses the image's existing stop signal. The enclosing durable
        # intent must be reconciled, never re-dispatched after a lost response.
        self._execute(
            ("container", "stop", "--time", "60", snapshot["container_id"]), None
        )

    def disable_predecessor(self, snapshot: dict[str, Any]) -> None:
        """The enclosing suspended handover owns this exact native-policy step."""
        from .installation_inventory import container
        from .installation_scope import ROLES

        if snapshot.get("role") not in ROLES:
            raise ValueError("ASC_INSTALL_HANDOVER_POLICY_SCOPE_INVALID")
        target = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        raw = self.inspect("container", snapshot["container_id"])
        if raw is None or container(raw, target, self.project) != snapshot:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        self._execute(
            ("container", "update", "--restart", "no", snapshot["container_id"]), None
        )

    def resource_name(self, role: str) -> str:
        self.labels(role)
        name = self.project + "_" + role
        if len(name) > 128:
            raise ValueError("ASC_INSTALL_DOCKER_NAME_INVALID")
        return name

    def rename_predecessor(self, snapshot: dict[str, Any], generation: str) -> None:
        from .installation_inventory import ROLES, container

        if (
            snapshot.get("role") not in ROLES
            or re.fullmatch(r"[a-f0-9]{64}", generation) is None
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_RENAME_SCOPE_INVALID")
        old = self.inspect("container", snapshot["container_id"])
        target = {k: snapshot[k] for k in ("role", "container_id", "image_id")}
        expected = {
            k: v for k, v in snapshot.items() if k not in {"finished_at", "config_hash"}
        }
        if (
            old is None
            or container(old, target, self.project, stopped=True) != expected
            or old["State"].get("FinishedAt") != snapshot["finished_at"]
            or old["Config"]["Labels"].get("com.docker.compose.config-hash")
            != snapshot["config_hash"]
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_PREDECESSOR_CHANGED")
        name = snapshot["name"].removeprefix("/") + "-asc-retired-" + generation[:16]
        if len(name) > 253 or self.inspect("container", name) is not None:
            raise ValueError("ASC_INSTALL_ACTIVATION_RETIRED_NAME_OCCUPIED")
        self._execute(["container", "rename", snapshot["container_id"], name], None)

    def remove_predecessor(self, snapshot: dict[str, Any], generation: str) -> None:
        """Remove only a bound stopped readonly shell; never force or remove data."""
        from .installation_inventory import ROLES, container

        if (
            snapshot.get("role") not in ROLES
            or re.fullmatch(r"[a-f0-9]{64}", generation) is None
        ):
            raise ValueError("ASC_INSTALL_RETIREMENT_SCOPE_INVALID")
        old = self.inspect("container", snapshot["container_id"])
        expected = {
            k: v for k, v in snapshot.items() if k not in {"finished_at", "config_hash"}
        }
        expected["name"] = (
            "/" + snapshot["name"].removeprefix("/") + "-asc-retired-" + generation[:16]
        )
        target = {k: snapshot[k] for k in ("role", "container_id", "image_id")}
        if (
            old is None
            or container(old, target, self.project, stopped=True) != expected
            or old["State"].get("FinishedAt") != snapshot["finished_at"]
            or old["Config"]["Labels"].get("com.docker.compose.config-hash")
            != snapshot["config_hash"]
        ):
            raise ValueError("ASC_INSTALL_RETIREMENT_PREDECESSOR_CHANGED")
        self._execute(["container", "rm", snapshot["container_id"]], None)

    def first_start(
        self, identifier: str, role: str, image: str, generation: str
    ) -> None:
        from .installation_scope import ROLES

        compute = role == "compute-runtime"
        if (
            role not in ROLES | {"compute-runtime"}
            or re.fullmatch(r"[a-f0-9]{64}", identifier) is None
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_START_SCOPE_INVALID")
        raw = self.inspect("container", identifier)
        labels = {
            **self.labels("advance-screening-" + role),
            "io.aelev.deployment": generation,
        }
        if (
            raw is None
            or raw.get("Image") != image
            or any(
                raw.get("Config", {}).get("Labels", {}).get(k) != v
                for k, v in labels.items()
            )
            or raw.get("State", {}).get("Status") != "created"
            or raw.get("RestartCount") != 0
            or raw.get("HostConfig", {}).get("RestartPolicy")
            != (
                {"Name": "on-failure", "MaximumRetryCount": 3}
                if compute
                else {"Name": "no", "MaximumRetryCount": 0}
            )
            or raw.get("HostConfig", {}).get("ReadonlyRootfs") is not True
            or raw.get("HostConfig", {}).get("Privileged") is not False
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_FIRST_START_UNCONFIRMED")
        self._execute(["container", "start", identifier], None)

    def _runtime_prefix(self, recipe: Path) -> list[str]:
        if not recipe.is_absolute() or recipe.name != "runtime.compose.json":
            raise ValueError("ASC_INSTALL_ACTIVATION_RECIPE_INVALID")
        return [
            "compose",
            "--project-name",
            self.project,
            "--env-file",
            "/dev/null",
            "--profile",
            "*",
            "-f",
            str(recipe),
        ]

    def recipe_hash(self, recipe: Path, role: str) -> bytes:
        from .installation_scope import ROLES

        if role not in ROLES:
            raise ValueError("ASC_INSTALL_ACTIVATION_ROLE_INVALID")
        return self._execute(
            [
                *self._runtime_prefix(recipe),
                "config",
                "--hash",
                "advance-screening-" + role,
            ],
            None,
        )

    def recipe_hashes(self, recipe: Path) -> dict[str, str]:
        """Hash all selected services without starting or reconciling containers."""
        raw = self._execute(
            [*self._runtime_prefix(recipe), "config", "--hash", "*"], None
        )
        if len(raw) > 65536:
            raise ValueError("ASC_INSTALL_PUBLICATION_SERVICE_HASHES_INVALID")
        values: dict[str, str] = {}
        for line in raw.decode().splitlines():
            match = re.fullmatch(r"(advance-screening-[a-z-]+) ([a-f0-9]{64})", line)
            if match is None or match[1] in values:
                raise ValueError("ASC_INSTALL_PUBLICATION_SERVICE_HASHES_INVALID")
            values[match[1]] = match[2]
        return values

    def runtime_oneshot(
        self, recipe: Path, role: str, image: str, payload: bytes | None
    ) -> bytes:
        if (
            role not in {"worker", "migrator"}
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
            or role == "worker"
            and (payload is None or len(payload) > 131072)
            or role == "migrator"
            and payload is not None
        ):
            raise ValueError("ASC_INSTALL_ACTIVATION_ONESHOT_ROLE_INVALID")
        self.wait_idle()
        name = self.project + "-asc-task-" + uuid.uuid4().hex[:12]
        labels = self.labels("operator-task")
        command = [
            *self._runtime_prefix(recipe),
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--name",
            name,
        ]
        for key, value in sorted(labels.items()):
            command += ["--label", key + "=" + value]
        if role == "worker":
            command += [
                "--entrypoint",
                "python",
                "advance-screening-worker",
                "-m",
                "advance_screening.installation_activation_probe",
            ]
        else:
            command += ["advance-screening-migrator"]
        return self._task_execute(command, payload, name, image, labels)

    def inspect(self, kind: str, name: str) -> dict[str, Any] | None:
        """A daemon failure is never confused with an absent resource."""
        if kind not in {"volume", "network", "container", "image"}:
            raise ValueError("ASC_INSTALL_DOCKER_KIND_INVALID")
        try:
            return self.json(kind, "inspect", "--format", "{{json .}}", name)
        except ValueError as error:
            if str(error) != "ASC_INSTALL_DOCKER_OPERATION_FAILED":
                raise
            # `inspect` exit 1 also means permission/transport failure. Confirm
            # absence with a separately successful exact-name listing.
            key = "reference" if kind == "image" else "name"
            command = [kind, "ls"]
            if kind == "container":
                command += ["--all"]
                if re.fullmatch(r"[a-f0-9]{64}", name):
                    key = "id"
                else:
                    # Docker's name filter is an unanchored regular expression.
                    # A retained predecessor is not the replacement's exact name.
                    name = "^/" + re.escape(name.removeprefix("/")) + "$"
            raw = self._execute(
                [*command, "--filter", key + "=" + name, "--format", "{{json .}}"],
                None,
            )
            if raw.strip():
                raise ValueError("ASC_INSTALL_DOCKER_INSPECTION_UNCONFIRMED") from None
            return None

    def require_owned(self, kind: str, name: str, role: str) -> dict[str, Any]:
        if kind in {"volume", "network"} and name != self.resource_name(role):
            raise ValueError("ASC_INSTALL_FOREIGN_DOCKER_RESOURCE")
        value = self.inspect(kind, name)
        if value is None or value.get("Labels") != self.labels(role):
            raise ValueError("ASC_INSTALL_FOREIGN_DOCKER_RESOURCE")
        return value

    def volume(self, role: str) -> str:
        name = self.resource_name(role)
        value = self.inspect("volume", name)
        expected = self.labels(role)
        if value is not None:
            if value.get("Labels") != expected:
                raise ValueError("ASC_INSTALL_FOREIGN_DOCKER_RESOURCE")
            return name
        arguments = ["volume", "create", "--driver", "local"]
        for key, item in sorted(expected.items()):
            arguments += ["--label", key + "=" + item]
        self._execute([*arguments, name], None)
        self.require_owned("volume", name, role)
        return name

    def image(self, reference: str, *, production: bool) -> str:
        image_reference(reference)
        if production and re.fullmatch(r".+@sha256:[a-f0-9]{64}", reference) is None:
            raise ValueError("ASC_INSTALL_IMAGE_REFERENCE_INVALID")
        value = self.inspect("image", reference)
        if value is None:
            self._execute(["pull", reference], None)
            value = self.inspect("image", reference)
        image_id = value.get("Id") if value else None
        if (
            not isinstance(image_id, str)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
        ):
            raise ValueError("ASC_INSTALL_IMAGE_UNCONFIRMED")
        return image_id

    def network(self, role: str, *, internal: bool, subnet: str | None = None) -> str:
        if subnet is not None:
            private_subnet(subnet)
        name = self.resource_name(role)
        record = self.inspect("network", name)
        if record is None:
            arguments = ["network", "create", "--driver", "bridge"]
            if internal:
                arguments.append("--internal")
            if subnet is not None:
                arguments += ["--subnet", subnet]
            for key, value in sorted(self.labels(role).items()):
                arguments += ["--label", key + "=" + value]
            self._execute([*arguments, name], None)
        record = self.require_owned("network", name, role)
        if not network_matches(record, internal=internal, subnet=subnet):
            raise ValueError("ASC_INSTALL_NETWORK_SCOPE_MISMATCH")
        return name

    def volume_consumers(self, name: str) -> list[str]:
        """Inspect references to one approved legacy volume, never alter its labels."""
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) is None:
            raise ValueError("ASC_INSTALL_STATE_VOLUME_SOURCE_INVALID")
        raw = self._execute(
            [
                "ps",
                "--all",
                "--no-trunc",
                "--filter",
                "volume=" + name,
                "--format",
                "{{.ID}}",
            ],
            None,
        )
        identifiers = raw.decode().splitlines()
        if (
            len(identifiers) > 32
            or len(set(identifiers)) != len(identifiers)
            or any(
                re.fullmatch(r"[a-f0-9]{64}", value) is None for value in identifiers
            )
        ):
            raise ValueError("ASC_INSTALL_STATE_VOLUME_CONSUMERS_INVALID")
        return sorted(identifiers)

    def task(
        self,
        *,
        image_id: str,
        module: str,
        arguments: Sequence[str] = (),
        volumes: Sequence[tuple[str, str, str, bool]] = (),
        payload: bytes | None = None,
        initialize_root: bool = False,
        network_role: str | None = None,
        routes: dict[str, str] | None = None,
        gpu_id: str | None = None,
    ) -> bytes:
        """Execute only shipped own preparation modules on verified own volumes."""
        if (
            module
            not in {
                "advance_screening.installation_material",
                "advance_screening.installation_spire",
                "advance_screening.installation_pairing",
                "advance_screening.installation_native",
                "advance_screening.compute_bootstrap",
                "advance_screening.installation_backup",
                "advance_screening.installation_restore",
                "advance_screening.installation_state_archive",
                "advance_screening.installation_egress_delivery",
                "advance_screening.installation_sso",
                "advance_screening.installation_egress_staging",
                "advance_screening.installation_tls_staging",
                "advance_screening.installation_compute_connection",
            }
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
        ):
            raise ValueError("ASC_INSTALL_TASK_NOT_ALLOWED")
        from .compute_selection import gpu_identifier
        from .compute_selection import validate as validate_selection
        from .installation_material import BOOTSTRAP_ROLES

        container_prepare = module == "advance_screening.compute_bootstrap" and list(
            arguments
        ) == ["prepare", "--root", "/var/lib/aelev-compute", "--selection-stdin"]
        if gpu_id is not None and not container_prepare:
            raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID")
        if container_prepare:
            if payload is None or len(payload) > 65536:
                raise ValueError("ASC_INSTALL_COMPUTE_TASK_SCOPE_INVALID")
            selected = validate_selection(json.loads(payload))
            if (selected["devices"] or [None])[0] != gpu_id:
                raise ValueError("ASC_INSTALL_COMPUTE_GPU_SCOPE_INVALID")
            if gpu_id is not None:
                gpu_identifier(gpu_id)

        bootstrap_root = False
        if any(role in BOOTSTRAP_ROLES for _, role, _, _ in volumes):
            if (
                module != "advance_screening.installation_material"
                or len(volumes) != 1
                or volumes[0][2] != "/var/lib/aelev-material"
                or network_role is not None
                or routes
                or not arguments
                or arguments[0] not in {"initialize", "seed", "verify"}
            ):
                raise ValueError("ASC_INSTALL_SPIRE_BOOTSTRAP_SCOPE_INVALID")
            image = self.inspect("image", image_id)
            if (
                image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.identity-import")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_SPIRE_IMAGE_UNCONFIRMED")
            if arguments[0] != "initialize":
                if (
                    list(arguments)
                    != [arguments[0], "--root", "/var/lib/aelev-material"]
                    or initialize_root
                    or payload is None
                    or volumes[0][3] != (arguments[0] == "verify")
                ):
                    raise ValueError("ASC_INSTALL_SPIRE_BOOTSTRAP_SCOPE_INVALID")
                bootstrap_root = True
        restore = module == "advance_screening.installation_restore"
        connecting = module == "advance_screening.installation_compute_connection"
        agent_project: str | None = None
        if connecting:
            if (
                len(arguments) != 2
                or arguments[0] != "--agent-project"
                or re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", arguments[1]) is None
                or initialize_root
                or network_role != "access"
                or payload is None
                or len(payload) > 131072
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_TASK_SCOPE_INVALID")
            from .installation_plan import Plan

            binding = json.loads(payload)
            plan = Plan.model_validate(binding["plan"])
            agent_project = plan.agent_project("control")
            if (
                arguments[1] != agent_project
                or plan.control.project != self.project
                or plan.installation_id != self.installation_id
                or binding.get("daemon_id") != self.daemon_id
                or list(volumes)
                != [
                    (
                        self.resource_name("database"),
                        "database",
                        "/run/secrets/database",
                        True,
                    ),
                    (
                        self.resource_name("model-release"),
                        "model-release",
                        "/var/lib/aelev-model-release",
                        True,
                    ),
                    (
                        self.resource_name("qwen-client"),
                        "qwen-client",
                        "/var/lib/aelev-asc-client",
                        False,
                    ),
                    (
                        agent_project + "_svid",
                        "svid",
                        "/var/lib/aelev-asc-client/qwen/svid",
                        True,
                    ),
                ]
                or (routes or {})
                != {host: "host-gateway" for host in plan.host_gateway_aliases}
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_TASK_SCOPE_INVALID")
            image = self.inspect("image", image_id)
            if (
                image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compute-binding")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_IMAGE_UNCONFIRMED")
        if module == "advance_screening.installation_tls_staging":
            from .installation_tls_staging import PAIRS

            image = self.inspect("image", image_id)
            role = arguments[3] if len(arguments) == 4 else ""
            if (
                role not in PAIRS
                or list(arguments)
                != ["--installation-id", self.installation_id, "--role", role]
                or initialize_root
                or network_role is not None
                or routes
                or gpu_id is not None
                or payload is None
                or len(payload) > 2 * 1024 * 1024
                or list(volumes)
                != [(self.resource_name(role), role, "/var/lib/aelev-material", False)]
                or image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.tls-staging-refresh")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_TLS_STAGING_TASK_SCOPE_INVALID")
        if module == "advance_screening.installation_egress_staging":
            image = self.inspect("image", image_id)
            if (
                list(arguments) != ["--installation-id", self.installation_id]
                or initialize_root
                or network_role is not None
                or routes
                or payload is None
                or len(payload) > 2 * 1024 * 1024
                or list(volumes)
                != [
                    (
                        self.resource_name("egress"),
                        "egress",
                        "/var/lib/aelev-material",
                        False,
                    )
                ]
                or image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.egress-staging-refresh")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_EGRESS_STAGING_TASK_SCOPE_INVALID")
        if module == "advance_screening.installation_sso":
            image = self.inspect("image", image_id)
            if (
                list(arguments)
                not in (
                    ["--daemon-id", self.daemon_id],
                    ["--daemon-id", self.daemon_id, "--verify-only"],
                )
                or initialize_root
                or network_role != "access"
                or payload is None
                or len(payload) > 65536
                or list(volumes)
                != [
                    (
                        self.resource_name("sso-state"),
                        "sso-state",
                        "/var/lib/aelev-sso-state",
                        False,
                    ),
                    (
                        self.resource_name("identity"),
                        "identity",
                        "/var/lib/aelev-sso-identity",
                        True,
                    ),
                    (
                        self.resource_name("identity-admin"),
                        "identity-admin",
                        "/var/lib/aelev-sso-admin",
                        True,
                    ),
                ]
                or image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.sso-initialization")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_SSO_TASK_SCOPE_INVALID")
        if module in {
            "advance_screening.installation_native",
            "advance_screening.compute_bootstrap",
        }:
            allowed = (
                list(arguments) == ["--stdin", "--root", "/var/lib/aelev-compute"]
                if module == "advance_screening.installation_native"
                else list(arguments)
                == ["prepare-native", "--root", "/var/lib/aelev-compute"]
                or container_prepare
            )
            image = self.inspect("image", image_id)
            if (
                not allowed
                or initialize_root
                or routes
                or network_role
                != (
                    "access"
                    if module == "advance_screening.compute_bootstrap"
                    else None
                )
                or (
                    (payload is not None and not container_prepare)
                    if module == "advance_screening.compute_bootstrap"
                    else payload is None or len(payload) > 65536
                )
                or list(volumes)
                != [
                    (
                        self.resource_name("compute-state"),
                        "compute-state",
                        "/var/lib/aelev-compute",
                        False,
                    )
                ]
                or image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compute-bootstrap")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_TASK_SCOPE_INVALID")
            if (
                container_prepare
                and image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.compute-container")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_IMAGE_UNCONFIRMED")
        if module == "advance_screening.installation_egress_delivery":
            image = self.inspect("image", image_id)
            describing = list(arguments) == [
                "--describe",
                "--installation-id",
                self.installation_id,
            ]
            expected_volumes = (
                [
                    (
                        self.resource_name("egress"),
                        "egress",
                        "/var/lib/aelev-egress",
                        True,
                    )
                ]
                if describing
                else [
                    (
                        self.resource_name("egress"),
                        "egress",
                        "/var/lib/aelev-egress",
                        False,
                    ),
                    (
                        self.resource_name("egress-status"),
                        "egress-status",
                        "/var/lib/aelev-egress-status",
                        False,
                    ),
                ]
            )
            if (
                initialize_root
                or network_role is not None
                or routes
                or (
                    payload is not None
                    if describing
                    else bool(arguments) or payload is None or len(payload) > 131072
                )
                or list(volumes) != expected_volumes
                or image is None
                or image.get("Id") != image_id
                or image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.egress-delivery")
                != "1"
                or describing
                and image.get("Config", {})
                .get("Labels", {})
                .get("io.aelev.asc.egress-binding")
                != "1"
            ):
                raise ValueError("ASC_INSTALL_EGRESS_DELIVERY_SCOPE_INVALID")
        if module == "advance_screening.installation_state_archive" and (
            initialize_root
            or network_role is not None
            or routes
            or payload is None
            or len(payload) > 4096
            or "--verify-only" not in arguments
            or list(volumes)
            != [
                (
                    self.resource_name("state-backup"),
                    "state-backup",
                    "/var/lib/aelev-state-backup",
                    True,
                )
            ]
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_VERIFIER_SCOPE_INVALID")
        if module == "advance_screening.installation_backup" and (
            initialize_root
            or payload is not None
            or network_role != "access"
            or list(volumes)
            != [
                (
                    self.resource_name("database"),
                    "database",
                    "/var/lib/aelev-database",
                    True,
                ),
                (
                    self.resource_name("database-backup"),
                    "database-backup",
                    "/var/lib/aelev-database-backup",
                    False,
                ),
            ]
        ):
            raise ValueError("ASC_INSTALL_BACKUP_SCOPE_INVALID")
        if restore and (
            initialize_root
            or payload is not None
            or network_role is not None
            or routes
            or list(volumes)
            != [
                (
                    self.resource_name("database-backup"),
                    "database-backup",
                    "/var/lib/aelev-database-backup",
                    True,
                ),
                (
                    self.resource_name("database-restore"),
                    "database-restore",
                    "/var/lib/aelev-database-restore",
                    False,
                ),
            ]
        ):
            raise ValueError("ASC_INSTALL_RESTORE_SCOPE_INVALID")
        name = self.project + "-asc-task-" + uuid.uuid4().hex[:12]
        expected = self.labels("operator-task")
        if initialize_root and (
            module != "advance_screening.installation_material"
            or not arguments
            or arguments[0] != "initialize"
            or payload is not None
            or network_role is not None
            or routes
        ):
            raise ValueError("ASC_INSTALL_INITIALIZER_SCOPE_INVALID")
        network = "none" if network_role is None else self.resource_name(network_role)
        if network_role is not None:
            self.require_owned("network", network, network_role)
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--network",
            network,
            "--memory",
            "512m" if restore else "256m",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/tmp:size=16m,mode=1777",
            "--user",
            "0:0" if initialize_root or bootstrap_root else "10001:10001",
        ]
        if restore:
            command += ["--cpus", "1"]
        if gpu_id is not None:
            command += ["--gpus", "device=" + gpu_id]
        if module == "advance_screening.installation_sso":
            command += ["--log-driver", "none"]
        if restore or (
            initialize_root and list(arguments[-2:]) == ["--role", "database-restore"]
        ):
            # The pinned postgres base declares this unused VOLUME. Override it
            # so helpers cannot leave anonymous storage outside the two owned volumes.
            command += ["--tmpfs", "/var/lib/postgresql/data:size=1m,mode=700"]
        if initialize_root:
            command += ["--cap-add", "CHOWN", "--cap-add", "FOWNER"]
        for hostname, address in (routes or {}).items():
            if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", hostname) is None:
                raise ValueError("ASC_INSTALL_TASK_ROUTE_INVALID")
            if address != "host-gateway":
                parsed = ipaddress.ip_address(address)
                if (
                    parsed.version != 4
                    or not parsed.is_private
                    or parsed.is_loopback
                    or parsed.is_unspecified
                ):
                    raise ValueError("ASC_INSTALL_TASK_ROUTE_INVALID")
            command += ["--add-host", hostname + ":" + address]
        if payload is not None:
            command += ["-i"]
        for key, value in sorted(expected.items()):
            command += ["--label", key + "=" + value]
        targets: set[str] = set()
        for volume, role, target, readonly in volumes:
            if connecting and role == "svid" and agent_project is not None:
                self.spire_resource(agent_project, "svid")
            else:
                self.require_owned("volume", volume, role)
            if (
                not (
                    target.startswith("/var/lib/aelev-")
                    or connecting
                    and target == "/run/secrets/database"
                )
                or re.fullmatch(r"/[A-Za-z0-9_/-]+", target) is None
                or ".." in target.split("/")
                or target in targets
            ):
                raise ValueError("ASC_INSTALL_TASK_MOUNT_INVALID")
            targets.add(target)
            command += [
                "--mount",
                "type=volume,source="
                + volume
                + ",target="
                + target
                + (",readonly" if readonly else ""),
            ]
        command += ["--entrypoint", "python", image_id, "-m", module, *arguments]
        return self._task_execute(command, payload, name, image_id, expected)

    def state_backup(
        self, inventory: dict[str, Any], *, role: str, image_id: str, daemon_id: str
    ) -> dict[str, Any]:
        """Archive one exact stopped journal; never stop or restart its writer."""
        import hashlib

        from .installation_state import ROLES, quiesced
        from .json_codec import encode

        if role not in ROLES or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
            raise ValueError("ASC_INSTALL_STATE_BACKUP_SCOPE_INVALID")
        if self.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
            raise ValueError("ASC_INSTALL_DOCKER_DAEMON_MISMATCH")
        self.require_idle()
        generation = quiesced(self, inventory)
        image = self.inspect("image", image_id)
        if (
            image is None
            or image.get("Id") != image_id
            or image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.state-archive-helper")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
        target = self.volume("state-backup")
        self.task(
            image_id=image_id,
            module="advance_screening.installation_material",
            initialize_root=True,
            arguments=(
                "initialize",
                "--root",
                "/var/lib/aelev-state-backup",
                "--role",
                "state-backup",
            ),
            volumes=[(target, "state-backup", "/var/lib/aelev-state-backup", False)],
        )
        if quiesced(self, inventory) != generation:
            raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
        name = self.project + "-asc-task-" + uuid.uuid4().hex[:12]
        expected = self.labels("operator-task")
        source_digest = hashlib.sha256(encode(generation[role])).hexdigest()
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--network",
            "none",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/tmp:size=16m,mode=1777",
            "--user",
            "10001:10001",
        ]
        for key, value in sorted(expected.items()):
            command += ["--label", key + "=" + value]
        command += [
            "--mount",
            "type=volume,source="
            + generation[role]["name"]
            + ",target=/var/lib/aelev-state-source,readonly",
            "--mount",
            "type=volume,source=" + target + ",target=/var/lib/aelev-state-backup",
            "--entrypoint",
            "python",
            image_id,
            "-m",
            "advance_screening.installation_state_archive",
            "--source-role",
            role,
            "--source-generation",
            source_digest,
            "--installation-id",
            self.installation_id,
            "--project",
            self.project,
            "--daemon-id",
            daemon_id,
        ]
        raw = self._task_execute(command, None, name, image_id, expected)
        if quiesced(self, inventory) != generation:
            raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        result = cast(dict[str, Any], result)
        if (
            set(result)
            != {
                "owner",
                "schema_version",
                "installation_id",
                "generation_sha256",
                "archive",
                "source",
                "runtime_switched",
            }
            or result.get("owner") != OWNER
            or type(result.get("schema_version")) is not int
            or result.get("schema_version") != 1
            or result.get("installation_id") != self.installation_id
            or result.get("generation_sha256")
            != hashlib.sha256(
                encode(
                    {
                        "owner": OWNER,
                        "schema_version": 1,
                        "source_role": role,
                        "source_generation": source_digest,
                    }
                )
            ).hexdigest()
            or result.get("runtime_switched") is not False
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        for key, fields in (
            ("archive", {"file", "bytes", "sha256"}),
            ("source", {"entries", "bytes", "sha256"}),
        ):
            proof = result[key]
            if not isinstance(proof, dict):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
            proof = cast(dict[str, Any], proof)
            if (
                set(proof) != fields
                or type(proof.get("bytes")) is not int
                or proof["bytes"] < 0
                or not isinstance(proof.get("sha256"), str)
                or re.fullmatch(r"[a-f0-9]{64}", proof["sha256"]) is None
            ):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        if (
            result["archive"]["file"]
            not in {"snapshot-1.tar", "snapshot-2.tar", "snapshot-3.tar"}
            or result["archive"]["bytes"] < 1024
            or type(result["source"]["entries"]) is not int
            or not 1 <= result["source"]["entries"] <= 100000
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        return result

    def verify_state_archive(
        self,
        *,
        image_id: str,
        role: str,
        generation: str,
        proof: dict[str, Any],
        daemon_id: str,
    ) -> dict[str, Any]:
        """Read only the exact old archive; no live journal or source mount."""
        from .installation_state import ROLES
        from .json_codec import encode

        if (
            role not in ROLES
            or re.fullmatch(r"[a-f0-9]{64}", generation) is None
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
            or self.json("info", "--format", "{{json .}}").get("ID") != daemon_id
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_VERIFIER_SCOPE_INVALID")
        image = self.inspect("image", image_id)
        if (
            image is None
            or image.get("Id") != image_id
            or image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.state-archive-verifier")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
        raw = self.task(
            image_id=image_id,
            module="advance_screening.installation_state_archive",
            arguments=(
                "--source-role",
                role,
                "--source-generation",
                generation,
                "--installation-id",
                self.installation_id,
                "--project",
                self.project,
                "--daemon-id",
                daemon_id,
                "--verify-only",
            ),
            volumes=[
                (
                    self.resource_name("state-backup"),
                    "state-backup",
                    "/var/lib/aelev-state-backup",
                    True,
                )
            ],
            payload=encode(proof),
        )
        value = json.loads(raw)
        if encode(value) != encode(proof):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        return proof

    def spire_resource(
        self, project: str, role: str, *, network: bool = False
    ) -> dict[str, Any]:
        """Read only a public provider resource, never its canonical contents."""
        if (
            re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", project) is None
            or (
                role not in {"installer", "bootstrap-output", "svid", "access"}
                and re.fullmatch(r"bootstrap-export-[a-f0-9-]{36}", role) is None
            )
            or network != (role == "access")
        ):
            raise ValueError("ASC_INSTALL_SPIRE_RESOURCE_SCOPE_INVALID")
        name = project + ("-" if network else "_") + role
        value = self.inspect("network" if network else "volume", name)
        expected = {
            "io.aelev.owner": "infrastructure-spire",
            "io.aelev.installation": project,
            "io.aelev.role": role,
        }
        if (
            value is None
            or value.get("Name") != name
            or not isinstance(value.get("Labels"), dict)
            or any(value["Labels"].get(k) != v for k, v in expected.items())
        ):
            raise ValueError("ASC_INSTALL_SPIRE_RESOURCE_UNCONFIRMED")
        if not network and (
            value.get("Driver") != "local"
            or value.get("Scope") != "local"
            or value.get("Options")
            != (
                {
                    "type": "tmpfs",
                    "device": "tmpfs",
                    "o": "size=2m,uid=10001,gid=10001,mode=0700",
                }
                if role == "svid"
                else None
            )
        ):
            raise ValueError("ASC_INSTALL_SPIRE_RESOURCE_UNCONFIRMED")
        if network and (
            value.get("Driver") != "bridge" or value.get("Internal") is not False
        ):
            raise ValueError("ASC_INSTALL_SPIRE_RESOURCE_UNCONFIRMED")
        return value

    def bootstrap_package(
        self, plan: Plan, operation_id: str, image: str
    ) -> dict[str, Any]:
        """Read only the exact public export via a networkless private pipe."""
        if (
            str(uuid.UUID(operation_id)) != operation_id
            or plan.control.project != self.project
            or plan.installation_id != self.installation_id
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None
        ):
            raise ValueError("ASC_INSTALL_SPIRE_EXPORT_SCOPE_INVALID")
        inspected = self.inspect("image", image)
        if (
            inspected is None
            or inspected.get("Id") != image
            or inspected.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.identity-import")
            != "1"
        ):
            raise ValueError("ASC_INSTALL_SPIRE_IMAGE_UNCONFIRMED")
        self.require_idle()
        source = self.spire_resource(
            plan.spire.project, "bootstrap-export-" + operation_id
        )["Name"]
        args = [
            "run",
            "--rm",
            "--name",
            self.project + "-asc-task-" + uuid.uuid4().hex[:12],
            "--read-only",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--network",
            "none",
            "--memory",
            "128m",
            "--pids-limit",
            "16",
            "--log-driver",
            "none",
            "--mount",
            "type=volume,source=" + source + ",target=/run/bootstrap-export,readonly",
        ]
        for key, value in sorted(self.labels("operator-task").items()):
            args += ["--label", key + "=" + value]
        args += [
            "--entrypoint",
            "python",
            image,
            "-m",
            "advance_screening.installation_bootstrap_export",
        ]
        raw = self._execute(args, None)
        if len(raw) > 360000:
            raise ValueError("ASC_INSTALL_SPIRE_EXPORT_UNCONFIRMED")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("ASC_INSTALL_SPIRE_EXPORT_UNCONFIRMED")
        return cast(dict[str, Any], value)

    def spire_task(
        self,
        plan: Plan,
        *,
        role: str,
        action: str,
        operation_id: str,
        images: dict[str, str],
        daemon_id: str,
    ) -> bytes:
        """Call only the pinned public SPIRE installer or own read-only SVID check."""
        if (
            role not in {"control", "compute"}
            or action
            not in {
                "authorize",
                "agent",
                "verify",
                "export-bootstrap",
                "agent-import",
                "agent-existing",
            }
            or plan.control.project != self.project
            or plan.installation_id != self.installation_id
            or str(uuid.UUID(operation_id)) != operation_id
            or set(images) != {"installer", "spire_runtime", "spire_operator"}
            or any(
                re.fullmatch(r"sha256:[a-f0-9]{64}", v) is None for v in images.values()
            )
            or self.json("info", "--format", "{{json .}}").get("ID") != daemon_id
        ):
            raise ValueError("ASC_INSTALL_SPIRE_TASK_SCOPE_INVALID")
        self.require_idle()
        agent_project = plan.agent_project(cast(Literal["control", "compute"], role))
        project = (
            plan.spire.project
            if action in {"authorize", "export-bootstrap"}
            else agent_project
        )
        image = images["installer"] if action == "verify" else images["spire_operator"]
        name = self.project + "-asc-task-" + uuid.uuid4().hex[:12]
        labels = self.labels("operator-task")
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--network",
            "none",
            "--memory",
            "384m",
            "--pids-limit",
            "64",
            "--tmpfs",
            "/tmp:size=32m,mode=1777",
        ]
        for key, value in sorted(labels.items()):
            command += ["--label", key + "=" + value]
        if action == "verify":
            source = self.spire_resource(agent_project, "svid")["Name"]
            command += [
                "--user",
                "10001:10001",
                "--mount",
                "type=volume,source=" + source + ",target=/run/svid,readonly",
                "--entrypoint",
                "python",
                image,
                "-m",
                "advance_screening.installation_identity_check",
                "--installation-id",
                self.installation_id,
                "--trust-domain",
                plan.spire.trust_domain,
                "--environment",
                plan.environment,
                "--role",
                role,
            ]
        else:
            if action not in {"agent-import", "agent-existing"}:
                self.spire_resource(plan.spire.project, "installer")
            if action in {"agent", "agent-import"}:
                if action == "agent":
                    self.spire_resource(plan.spire.project, "bootstrap-output")
                # This is the public provider bootstrap's exact installer volume,
                # not a consumer-owned copy of SPIRE registration or node state.
                if self.inspect("volume", project + "_installer") is None:
                    arguments = ["volume", "create", "--driver", "local"]
                    for key, value in sorted(
                        {
                            "io.aelev.owner": "infrastructure-spire",
                            "io.aelev.installation": project,
                            "io.aelev.role": "installer",
                        }.items()
                    ):
                        arguments += ["--label", key + "=" + value]
                    self._execute([*arguments, project + "_installer"], None)
            installation = self.spire_resource(project, "installer")["Name"]
            command += [
                "--user",
                "0:0",
                "--mount",
                "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                "--mount",
                "type=volume,source=" + installation + ",target=/installation",
            ]
            if action in {"authorize", "export-bootstrap"}:
                source_role = "spire-" + role + "-request"
                source = self.require_owned(
                    "volume", self.resource_name(source_role), source_role
                )["Name"]
                command += [
                    "--mount",
                    "type=volume,source=" + source + ",target=/run/input,readonly",
                ]
            elif action == "agent-import":
                source_role = "spire-" + role + "-bootstrap"
                source = self.require_owned(
                    "volume", self.resource_name(source_role), source_role
                )["Name"]
                command += [
                    "--mount",
                    "type=volume,source=" + source + ",target=/run/input,readonly",
                ]
            command += [
                "--entrypoint",
                "python",
                image,
                "-m",
                "aelev_spire.installation",
                "agent" if action in {"agent-import", "agent-existing"} else action,
                "--project",
                project,
                "--daemon-id",
                daemon_id,
                "--host-os",
                "Linux",
                "--runtime-image",
                images["spire_runtime"],
            ]
            if action in {"agent", "agent-import", "agent-existing"}:
                command += [
                    "--compose-project",
                    plan.agent_compose_project(
                        cast(Literal["control", "compute"], role)
                    ),
                    "--container-name",
                    plan.agent_container_name(
                        cast(Literal["control", "compute"], role)
                    ),
                ]
            if action == "agent":
                command += [
                    "--bootstrap-volume",
                    plan.spire.project + "_bootstrap-output",
                    "--bootstrap-operation",
                    operation_id,
                ]
                if plan.spire.address.host == "spire-server":
                    network = self.spire_resource(
                        plan.spire.project, "access", network=True
                    )
                    command += ["--access-network", network["Name"]]
            elif action == "agent-import":
                command += [
                    "--exported-bootstrap",
                    "--bootstrap-operation",
                    operation_id,
                ]
        return self._task_execute(command, None, name, image, labels)

    def require_idle(self) -> None:
        """Do not start another stage while an earlier scoped helper may write."""
        expected = self.labels("operator-task")
        command = ["ps", "--all", "--no-trunc"]
        for key, value in sorted(expected.items()):
            command += ["--filter", "label=" + key + "=" + value]
        command += ["--format", "{{.ID}}"]
        identifiers = self._execute(command, None).decode().splitlines()
        if (
            len(identifiers) > 64
            or len(set(identifiers)) != len(identifiers)
            or any(
                re.fullmatch(r"[a-f0-9]{64}", value) is None for value in identifiers
            )
        ):
            raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")
        for identifier in identifiers:
            record = self.inspect("container", identifier)
            if record is None:
                continue  # Confirmed auto-removal is terminal, not a timeout.
            if record.get("Id") != identifier or any(
                record.get("Config", {}).get("Labels", {}).get(key) != value
                for key, value in expected.items()
            ):
                raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")

            raw_state: object = record.get("State")
            if not isinstance(raw_state, dict):
                raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")
            state = cast(dict[str, Any], raw_state)
            if state.get("Running") is True:
                raise ValueError("ASC_INSTALL_TASK_STILL_RUNNING")
            if (
                state.get("Running") is not False
                or state.get("Status") not in {"exited", "dead"}
                or type(state.get("ExitCode")) is not int
            ):
                raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")

    def wait_idle(self, *, timeout: float = 1260) -> None:
        """Bounded observation only; a timeout never terminates or restarts helpers."""
        deadline = time.monotonic() + max(0, timeout)
        while True:
            try:
                self.require_idle()
                return
            except ValueError as error:
                if str(error) not in {
                    "ASC_INSTALL_TASK_STILL_RUNNING",
                    "ASC_INSTALL_DOCKER_DEADLINE",
                    "ASC_INSTALL_DOCKER_OPERATION_FAILED",
                    "ASC_INSTALL_DOCKER_INSPECTION_UNCONFIRMED",
                }:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(2, remaining))

    def read_public(self, snapshot: dict[str, Any], kind: str) -> bytes:
        """Copy fixed public artifacts from one exact own instance; never exec it."""
        from .installation_inventory import container

        role = snapshot.get("role")
        if role == "ui" and kind in {"ui-assets", "ui-settings", "ui-nginx"}:
            path = {
                "ui-assets": "/usr/share/nginx/html/.",
                "ui-settings": "/run/aelev-ui/runtime-config.json",
                "ui-nginx": "/etc/nginx/conf.d/default.conf",
            }[kind]
            if kind == "ui-settings" and not any(
                item["target"] == "/run/aelev-ui" and item["read_only"]
                for item in snapshot["mounts"]
            ):
                raise ValueError("ASC_INSTALL_PUBLIC_SOURCE_NOT_MOUNTED")
        elif role in {"worker", "trainer"} and kind == "model-release":
            path = snapshot["environment"].get("AELEV_ASC_MODEL_FILE", "")
            if re.fullmatch(
                r"/run/model/[A-Za-z0-9_.-]{1,128}\.json", path
            ) is None or not any(
                item["target"] == "/run/model" and item["read_only"]
                for item in snapshot["mounts"]
            ):
                raise ValueError("ASC_INSTALL_PUBLIC_SOURCE_NOT_MOUNTED")
        else:
            raise ValueError("ASC_INSTALL_PUBLIC_SOURCE_SCOPE_INVALID")
        target = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        before = self.inspect("container", target["container_id"])
        if before is None or container(before, target, self.project) != snapshot:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        raw = self._execute(["cp", target["container_id"] + ":" + path, "-"], None)
        after = self.inspect("container", target["container_id"])
        if after is None or container(after, target, self.project) != snapshot:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        return raw

    def read_material(
        self, snapshot: dict[str, Any], *, image_id: str, role: str
    ) -> bytes:
        """Read fixed secret paths from one exact predecessor, never host paths."""
        from .installation_inventory import container
        from .installation_migration_material import SOURCES

        if (
            role not in SOURCES
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_SCOPE_INVALID")
        target = {key: snapshot[key] for key in ("role", "container_id", "image_id")}
        before = self.inspect("container", target["container_id"])
        if before is None or container(before, target, self.project) != snapshot:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        if not any(
            item["target"] in {SOURCES[role], SOURCES[role] + "/ca.crt"}
            and item["read_only"]
            for item in snapshot["mounts"]
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_NOT_MOUNTED")
        raw_groups: Any = before["HostConfig"].get("GroupAdd") or []
        if not isinstance(raw_groups, list):
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_USER_INVALID")
        groups = cast(list[Any], raw_groups)
        if (
            before["Config"].get("User") != "10001:10001"
            or len(groups) > 16
            or any(
                not isinstance(group, str)
                or re.fullmatch(r"[0-9]{1,10}", group) is None
                or not 0 < int(group) < 2**31
                for group in groups
            )
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_USER_INVALID")
        name = self.project + "-asc-task-" + uuid.uuid4().hex[:12]
        expected = self.labels("operator-task")
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--network",
            "none",
            "--memory",
            "128m",
            "--pids-limit",
            "32",
            "--user",
            "10001:10001",
            "--volumes-from",
            target["container_id"] + ":ro",
        ]
        for group in groups:
            command += ["--group-add", group]
        for key, value in sorted(expected.items()):
            command += ["--label", key + "=" + value]
        command += [
            "--entrypoint",
            "python",
            image_id,
            "-m",
            "advance_screening.installation_migration_material",
            "--installation-id",
            self.installation_id,
            "--role",
            role,
        ]
        raw = self._task_execute(command, None, name, image_id, expected)
        after = self.inspect("container", target["container_id"])
        if (
            after is None
            or container(after, target, self.project) != snapshot
            or after["HostConfig"].get("GroupAdd")
            != before["HostConfig"].get("GroupAdd")
            or after["Config"].get("User") != before["Config"].get("User")
        ):
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        return raw

    def _task_execute(
        self,
        command: Sequence[str],
        payload: bytes | None,
        name: str,
        image_id: str,
        expected: dict[str, str],
    ) -> bytes:
        """Observation timeout never authorizes terminating a helper process."""
        try:
            return self._execute(command, payload)
        except ValueError as error:
            if str(error) == "ASC_INSTALL_DOCKER_DEADLINE":
                # The CLI observer can time out while the helper still works.
                # Ownership proof permits diagnosis, not destructive cleanup.
                record = self.inspect("container", name)
                if (
                    record is None
                    or record.get("Name") != "/" + name
                    or record.get("Image") != image_id
                    or any(
                        record.get("Config", {}).get("Labels", {}).get(key) != value
                        for key, value in expected.items()
                    )
                    or not isinstance(record.get("Id"), str)
                    or re.fullmatch(r"[a-f0-9]{64}", record["Id"]) is None
                ):
                    raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED") from None
                if record.get("State", {}).get("Running") is True:
                    raise ValueError("ASC_INSTALL_TASK_STILL_RUNNING") from None
                raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED") from None
            raise
