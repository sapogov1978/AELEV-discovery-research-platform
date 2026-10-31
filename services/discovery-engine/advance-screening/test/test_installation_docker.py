"""Exact Docker scope and failure classification; no working daemon is called."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

import pytest

from advance_screening import installation_docker
from advance_screening.installation_docker import Docker

INSTALLATION = "173d90f7-0918-4255-a645-3762be298287"
IMAGE = "sha256:" + "a" * 64


class Engine:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.volumes: dict[str, dict[str, Any]] = {}
        self.networks: dict[str, dict[str, Any]] = {}
        self.containers: dict[str, dict[str, Any]] = {}
        self.timeout = False
        self.foreign_task = False
        self.list_failure = False

    def __call__(self, arguments: Sequence[str], _: bytes | None) -> bytes:
        args = list(arguments)
        self.commands.append(args)
        if args[0] == "info":
            return json.dumps({"ID": "test-engine", "OSType": "linux"}).encode()
        if args[:2] in (
            ["volume", "inspect"],
            ["container", "inspect"],
            ["network", "inspect"],
        ):
            storage = {
                "volume": self.volumes,
                "container": self.containers,
                "network": self.networks,
            }[args[0]]
            value = storage.get(args[-1])
            if value is None:
                raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
            return json.dumps(value).encode()
        if args[:2] in (["volume", "ls"], ["network", "ls"]):
            if self.list_failure:
                raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
            return b""
        if args[:2] == ["container", "ls"]:
            if self.list_failure:
                raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
            key, pattern = args[args.index("--filter") + 1].split("=", 1)
            return b"\n".join(
                json.dumps(value).encode()
                for name, value in self.containers.items()
                if (
                    re.search(pattern, "/" + name) is not None
                    if key == "name"
                    else value["Id"].startswith(pattern)
                )
            )
        if args[:2] in (["volume", "create"], ["network", "create"]):
            labels = dict(
                args[index + 1].split("=", 1)
                for index, item in enumerate(args)
                if item == "--label"
            )
            if args[0] == "volume":
                self.volumes[args[-1]] = {"Name": args[-1], "Labels": labels}
            else:
                self.networks[args[-1]] = {
                    "Name": args[-1],
                    "Labels": labels,
                    "Driver": "bridge",
                    "Internal": "--internal" in args,
                    "IPAM": {
                        "Config": (
                            [{"Subnet": args[args.index("--subnet") + 1]}]
                            if "--subnet" in args
                            else []
                        )
                    },
                }
            return args[-1].encode()
        if args[0] == "run":
            name = args[args.index("--name") + 1]
            labels = dict(
                args[index + 1].split("=", 1)
                for index, item in enumerate(args)
                if item == "--label"
            )
            if self.foreign_task:
                labels["io.aelev.installation"] = "another"
            self.containers[name] = {
                "Name": "/" + name,
                "Id": "b" * 64,
                "Image": IMAGE,
                "Config": {"Labels": labels},
                "State": {"Running": True},
            }
            if self.timeout:
                raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
            return b'{"status":"complete"}'
        if args[:2] == ["rm", "--force"]:
            return b""
        pytest.fail("unexpected Docker operation: " + args[0])


def docker(engine: Engine) -> Docker:
    return Docker("owner-test", INSTALLATION, "test-engine", executor=engine)


def test_volume_create_repeat_and_labels() -> None:
    engine = Engine()
    owner = docker(engine)
    assert owner.volume("client") == "owner-test_client"
    assert owner.volume("client") == "owner-test_client"
    assert sum(args[:2] == ["volume", "create"] for args in engine.commands) == 1
    assert engine.volumes["owner-test_client"]["Labels"] == owner.labels("client")


def test_foreign_volume_is_not_adopted() -> None:
    engine = Engine()
    engine.volumes["owner-test_client"] = {"Labels": {"io.aelev.owner": "another"}}
    with pytest.raises(ValueError, match="FOREIGN"):
        docker(engine).volume("client")
    assert all(args[:2] != ["volume", "create"] for args in engine.commands)


def test_inspect_transport_failure_is_not_absence() -> None:
    engine = Engine()
    engine.list_failure = True
    with pytest.raises(ValueError, match="OPERATION_FAILED"):
        docker(engine).volume("client")
    assert all(args[:2] != ["volume", "create"] for args in engine.commands)


@pytest.mark.parametrize(
    "name", ["owner-test_api", "/owner-test_api", "owner.test_api"]
)
def test_absent_container_does_not_match_retained_predecessor(name: str) -> None:
    engine = Engine()
    engine.containers[name.removeprefix("/") + "-asc-retired-generation"] = {
        "Id": "b" * 64
    }
    assert docker(engine).inspect("container", name) is None
    assert engine.commands[-1][3:5] == [
        "--filter",
        "name=^/" + re.escape(name.removeprefix("/")) + "$",
    ]


def test_container_name_filter_does_not_interpret_dots() -> None:
    engine = Engine()
    engine.containers["ownerXtest_api"] = {"Id": "b" * 64}
    assert docker(engine).inspect("container", "owner.test_api") is None


@pytest.mark.parametrize("name", ["owner-test_api", "b" * 64])
def test_failed_inspect_with_exact_container_in_listing_is_not_absence(
    name: str,
) -> None:
    engine = Engine()
    engine.containers["owner-test_api"] = {"Id": "b" * 64}

    def execute(arguments: Sequence[str], data: bytes | None) -> bytes:
        if list(arguments)[:2] == ["container", "inspect"]:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return engine(arguments, data)

    owner = Docker("owner-test", INSTALLATION, "test-engine", executor=execute)
    with pytest.raises(ValueError, match="INSPECTION_UNCONFIRMED"):
        owner.inspect("container", name)


def test_failed_container_listing_is_not_absence() -> None:
    engine = Engine()
    engine.list_failure = True
    with pytest.raises(ValueError, match="OPERATION_FAILED"):
        docker(engine).inspect("container", "owner-test_api")


def test_task_has_no_docker_socket_and_only_owned_volume() -> None:
    engine = Engine()
    owner = docker(engine)
    name = owner.volume("client")
    owner.task(
        image_id=IMAGE,
        module="advance_screening.installation_spire",
        volumes=[(name, "client", "/var/lib/aelev-client", True)],
    )
    command = next(args for args in engine.commands if args[0] == "run")
    assert not any("docker.sock" in part for part in command)
    assert (
        "type=volume,source=owner-test_client,target=/var/lib/aelev-client,readonly"
        in command
    )
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--cap-drop") + 1] == "ALL"


def test_backup_helper_gets_only_own_database_and_private_destination() -> None:
    engine = Engine()
    owner = docker(engine)
    source, target = owner.volume("database"), owner.volume("database-backup")
    owner.network("access", internal=False)
    owner.task(
        image_id=IMAGE,
        module="advance_screening.installation_backup",
        volumes=[
            (source, "database", "/var/lib/aelev-database", True),
            (target, "database-backup", "/var/lib/aelev-database-backup", False),
        ],
        network_role="access",
    )
    command = next(args for args in engine.commands if args[0] == "run")
    assert not any("docker.sock" in part for part in command)
    assert command[command.index("--user") + 1] == "10001:10001"
    assert command[command.index("--network") + 1] == "owner-test_access"
    assert (
        "type=volume,source=owner-test_database,target=/var/lib/aelev-database,readonly"
        in command
    )


@pytest.mark.parametrize(
    ("module", "deadline"),
    [
        ("advance_screening.installation_backup", 660),
        ("advance_screening.installation_activation_probe", 660),
        ("advance_screening.installation_restore", 1260),
        ("advance_screening.installation_material", 180),
    ],
)
def test_observer_respects_each_bounded_helper_deadline(
    monkeypatch: pytest.MonkeyPatch, module: str, deadline: int
) -> None:
    import subprocess

    def execute(
        arguments: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["timeout"] == deadline
        assert kwargs["capture_output"] is True
        return subprocess.CompletedProcess(arguments, 0, stdout=b"{}", stderr=b"")

    monkeypatch.setattr(installation_docker.subprocess, "run", execute)
    assert installation_docker.execute(["run", IMAGE, "-m", module], None) == b"{}"


def test_compose_runtime_probe_observer_keeps_the_full_audit_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    def execute(
        arguments: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["timeout"] == 660
        return subprocess.CompletedProcess(arguments, 0, stdout=b"{}", stderr=b"")

    monkeypatch.setattr(installation_docker.subprocess, "run", execute)
    assert (
        installation_docker.execute(
            [
                "compose",
                "--project-name",
                "owner-test",
                "-f",
                "/var/lib/aelev-installation/runtime.compose.json",
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python",
                "advance-screening-worker",
                "-m",
                "advance_screening.installation_activation_probe",
            ],
            b"{}",
        )
        == b"{}"
    )


@pytest.mark.parametrize(
    "target", ["/", "/var/lib/aelev-state/../foreign", "/var/run/docker.sock"]
)
def test_task_refuses_dangerous_mount_target(target: str) -> None:
    engine = Engine()
    owner = docker(engine)
    name = owner.volume("client")
    with pytest.raises(ValueError, match="MOUNT_INVALID"):
        owner.task(
            image_id=IMAGE,
            module="advance_screening.installation_spire",
            volumes=[(name, "client", target, False)],
        )
    assert all(args[0] != "run" for args in engine.commands)


def test_task_timeout_preserves_confirmed_live_own_helper() -> None:
    engine = Engine()
    engine.timeout = True
    with pytest.raises(ValueError, match="TASK_STILL_RUNNING"):
        docker(engine).task(
            image_id=IMAGE, module="advance_screening.installation_spire"
        )
    assert all(args[0] != "rm" for args in engine.commands)


def test_task_timeout_keeps_unknown_or_foreign_container() -> None:
    engine = Engine()
    engine.timeout = True
    engine.foreign_task = True
    with pytest.raises(ValueError, match="STATE_UNCONFIRMED"):
        docker(engine).task(
            image_id=IMAGE, module="advance_screening.installation_spire"
        )
    assert all(args[0] != "rm" for args in engine.commands)


@pytest.mark.parametrize(
    "state",
    [
        "running",
        "created",
        "exited",
        "dead",
        "absent",
        "unconfirmed",
        "foreign",
        "malformed",
    ],
)
def test_idle_guard_uses_authoritative_own_helper_state(state: str) -> None:
    class PendingEngine(Engine):
        def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
            args = list(arguments)
            if args[0] == "ps":
                self.commands.append(args)
                return ("b" * 64 + "\n").encode()
            if args[:2] == ["container", "inspect"]:
                self.commands.append(args)
                if state in {"absent", "unconfirmed"}:
                    raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
                labels = owner.labels("operator-task")
                if state == "foreign":
                    labels["io.aelev.installation"] = "another"
                return json.dumps(
                    {
                        "Id": "b" * 64,
                        "Config": {"Labels": labels},
                        "State": (
                            None
                            if state == "malformed"
                            else {
                                "Running": state == "running",
                                "Status": state,
                                "ExitCode": 0,
                            }
                        ),
                    }
                ).encode()
            if args[:2] == ["container", "ls"]:
                self.commands.append(args)
                assert "--all" in args and "id=" + "b" * 64 in args
                return b'{"ID":"still present"}' if state == "unconfirmed" else b""
            return super().__call__(arguments, payload)

    engine = PendingEngine()
    owner = docker(engine)
    if state in {"exited", "dead", "absent"}:
        owner.require_idle()
    else:
        code = "TASK_STILL_RUNNING" if state == "running" else "UNCONFIRMED"
        with pytest.raises(ValueError, match=code):
            owner.require_idle()
    assert all(
        args[0] not in {"rm", "run", "start", "restart"} for args in engine.commands
    )
    command = next(args for args in engine.commands if args[0] == "ps")
    for key, value in owner.labels("operator-task").items():
        assert "label=" + key + "=" + value in command


@pytest.mark.parametrize(
    "change", ["network", "source-write", "extra-volume", "payload"]
)
def test_backup_task_cannot_expand_its_two_volume_scope(change: str) -> None:
    engine = Engine()
    owner = docker(engine)
    source, target = owner.volume("database"), owner.volume("database-backup")
    volumes = [
        (source, "database", "/var/lib/aelev-database", True),
        (target, "database-backup", "/var/lib/aelev-database-backup", False),
    ]
    network = "access"
    payload = None
    if change == "network":
        network = "other"
    elif change == "source-write":
        volumes[0] = (*volumes[0][:3], False)
    elif change == "extra-volume":
        volumes.append(volumes[-1])
    else:
        payload = b"not allowed"
    with pytest.raises(ValueError, match="BACKUP_SCOPE_INVALID"):
        owner.task(
            image_id=IMAGE,
            module="advance_screening.installation_backup",
            volumes=volumes,
            network_role=network,
            payload=payload,
        )
    assert not any(args[0] == "run" for args in engine.commands)


@pytest.mark.parametrize(
    "code",
    [
        "ASC_INSTALL_TASK_STILL_RUNNING",
        "ASC_INSTALL_TASK_STATE_UNCONFIRMED",
        "ASC_INSTALL_DOCKER_DEADLINE",
        "ASC_INSTALL_DOCKER_OPERATION_FAILED",
        "ASC_INSTALL_DOCKER_INSPECTION_UNCONFIRMED",
    ],
)
def test_observation_budget_never_becomes_restart_or_success(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    engine = Engine()
    owner = docker(engine)

    def pending() -> None:
        raise ValueError(code)

    monkeypatch.setattr(owner, "require_idle", pending)
    with pytest.raises(ValueError, match=code):
        owner.wait_idle(timeout=0)
    assert [args[0] for args in engine.commands] == ["info"]


def test_transient_observation_failure_is_repolled_not_called_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from advance_screening import installation_docker as transport

    owner = docker(Engine())
    reads = 0
    sleeps: list[float] = []

    def inspect_again() -> None:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")

    monkeypatch.setattr(owner, "require_idle", inspect_again)
    monkeypatch.setattr(transport.time, "sleep", sleeps.append)
    owner.wait_idle(timeout=10)
    assert reads == 2 and len(sleeps) == 1


def test_production_image_requires_digest() -> None:
    engine = Engine()
    with pytest.raises(ValueError, match="REFERENCE_INVALID"):
        docker(engine).image("aelev/advance-screening:latest", production=True)
    assert len(engine.commands) == 1


def test_foreign_daemon_is_rejected() -> None:
    with pytest.raises(ValueError, match="DAEMON_MISMATCH"):
        Docker("owner-test", INSTALLATION, "another", executor=Engine())


def test_arbitrary_module_is_not_an_installation_hook() -> None:
    engine = Engine()
    with pytest.raises(ValueError, match="TASK_NOT_ALLOWED"):
        docker(engine).task(image_id=IMAGE, module="subprocess")
    assert all(args[0] != "run" for args in engine.commands)


def test_owned_network_create_repeat_and_isolation() -> None:
    engine = Engine()
    owner = docker(engine)
    assert owner.network("telemetry", internal=True) == "owner-test_telemetry"
    owner.network("telemetry", internal=True)
    assert sum(args[:2] == ["network", "create"] for args in engine.commands) == 1
    with pytest.raises(ValueError, match="NETWORK_SCOPE_MISMATCH"):
        owner.network("telemetry", internal=False)


def test_foreign_network_is_not_adopted() -> None:
    engine = Engine()
    engine.networks["owner-test_access"] = {"Labels": {}}
    with pytest.raises(ValueError, match="FOREIGN"):
        docker(engine).network("access", internal=False)
    assert all(args[:2] != ["network", "create"] for args in engine.commands)


def test_initializer_only_chowns_one_owned_empty_volume() -> None:
    engine = Engine()
    owner = docker(engine)
    name = owner.volume("database")
    owner.task(
        image_id=IMAGE,
        module="advance_screening.installation_material",
        arguments=[
            "initialize",
            "--root",
            "/var/lib/aelev-material",
            "--role",
            "database",
        ],
        volumes=[(name, "database", "/var/lib/aelev-material", False)],
        initialize_root=True,
    )
    command = next(args for args in engine.commands if args[0] == "run")
    assert command[command.index("--user") + 1] == "0:0"
    assert "CHOWN" in command and "FOWNER" in command
    assert "SYS_ADMIN" not in command and "--privileged" not in command
    assert command[command.index("--network") + 1] == "none"


def test_initializer_cannot_run_an_arbitrary_root_module() -> None:
    engine = Engine()
    with pytest.raises(ValueError, match="INITIALIZER_SCOPE_INVALID"):
        docker(engine).task(
            image_id=IMAGE,
            module="advance_screening.installation_pairing",
            arguments=["initialize"],
            initialize_root=True,
        )
    assert all(args[0] != "run" for args in engine.commands)


def test_provider_task_uses_only_own_network_and_declared_routes() -> None:
    engine = Engine()
    owner = docker(engine)
    owner.network("access", internal=False)
    owner.task(
        image_id=IMAGE,
        module="advance_screening.installation_spire",
        network_role="access",
        routes={"db.example.invalid": "host-gateway"},
    )
    command = next(args for args in engine.commands if args[0] == "run")
    assert command[command.index("--network") + 1] == "owner-test_access"
    assert command[command.index("--add-host") + 1] == "db.example.invalid:host-gateway"


@pytest.mark.parametrize("address", ["8.8.8.8", "127.0.0.1", "0.0.0.0", "::1"])
def test_task_refuses_unbounded_route(address: str) -> None:
    engine = Engine()
    with pytest.raises(ValueError, match="TASK_ROUTE_INVALID"):
        docker(engine).task(
            image_id=IMAGE,
            module="advance_screening.installation_spire",
            routes={"provider.example.invalid": address},
        )
    assert all(args[0] != "run" for args in engine.commands)


def test_explicit_subnet_is_verified_not_silently_changed() -> None:
    engine = Engine()
    owner = docker(engine)
    owner.network("access", internal=False, subnet="172.16.250.0/28")
    owner.network("access", internal=False, subnet="172.16.250.0/28")
    with pytest.raises(ValueError, match="NETWORK_SCOPE_MISMATCH"):
        owner.network("access", internal=False, subnet="172.16.250.16/28")
    assert sum(args[:2] == ["network", "create"] for args in engine.commands) == 1


@pytest.mark.parametrize(
    "subnet", ["0.0.0.0/0", "8.8.8.0/24", "10.0.0.0/8", "fd00::/64"]
)
def test_network_rejects_unbounded_or_public_subnet(subnet: str) -> None:
    engine = Engine()
    with pytest.raises(ValueError, match="NETWORK_SUBNET_INVALID"):
        docker(engine).network("access", internal=False, subnet=subnet)
    assert all(args[:2] != ["network", "create"] for args in engine.commands)
