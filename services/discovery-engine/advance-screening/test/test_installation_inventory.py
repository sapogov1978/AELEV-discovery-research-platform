"""Existing-site inventory never adopts names, executes code or exports secrets."""

import copy
import json
from typing import Any

import pytest

from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import (
    ROLES,
    SQL_ROLES,
    collect,
    discover,
    public_environment,
)

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def fixture() -> tuple[Docker, dict[str, Any], dict[str, Any], list[list[str]]]:
    records: dict[str, Any] = {}
    request: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "project": "existing-discovery",
        "targets": [],
    }
    for index, role in enumerate(sorted(ROLES), 1):
        identifier = f"{index:064x}"
        image = "sha256:" + "a" * 64
        request["targets"].append(
            {"role": role, "container_id": identifier, "image_id": image}
        )
        if role in SQL_ROLES:
            command = ["python", "-m", "advance_screening.runtime", role]
        elif role == "ui":
            command = ["/docker-entrypoint.sh", "nginx", "-g", "daemon off;"]
        elif role == "status-publisher":
            command = ["python", "-m", "advance_screening.status_publisher", "run"]
        else:
            command = [
                "python",
                "/opt/aelev/delivery.py",
                "run",
                "--config",
                "/etc/aelev/sender.local.json",
            ]
        records[identifier] = {
            "Id": identifier,
            "Image": image,
            "Name": "/existing-" + role,
            "Config": {
                "Entrypoint": command,
                "Cmd": [],
                "Labels": {
                    "com.docker.compose.project": "existing-discovery",
                    "com.docker.compose.service": "advance-screening-" + role,
                },
                "Env": [
                    "AELEV_ASC_MODE=SERVICE",
                    "AELEV_ASC_DATABASE_URL_FILE=/run/secrets/database/url",
                    "AELEV_ASC_MODEL_DIGEST=sha256:" + "b" * 64,
                    "UNRELATED_SECRET=DO_NOT_EXPORT",
                    "AELEV_ASC_UNKNOWN_PASSWORD=ALSO_PRIVATE",
                ],
            },
            "State": {
                "Running": True,
                "Paused": False,
                "Restarting": False,
                "OOMKilled": False,
                "StartedAt": "2026-10-20T12:00:00Z",
            },
            "HostConfig": {
                "Privileged": False,
                "ReadonlyRootfs": True,
                "NetworkMode": "private",
                "RestartPolicy": {"Name": "no"},
                "PortBindings": {},
            },
            "RestartCount": 3,
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/owner/database",
                    "Destination": "/run/secrets/database",
                    "RW": False,
                }
            ],
        }
    calls: list[list[str]] = []

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        assert payload is None
        args = list(arguments)
        calls.append(args)
        if args[0] == "info":
            return json.dumps({"ID": "test-engine", "OSType": "linux"}).encode()
        assert args[:2] == ["container", "inspect"]
        return json.dumps(records[args[-1]]).encode()

    return (
        Docker("existing-discovery", INSTALLATION, "test-engine", executor=execute),
        request,
        records,
        calls,
    )


def test_inventory_is_read_only_exact_and_redacted() -> None:
    docker, request, _, calls = fixture()
    before = copy.deepcopy(request)
    result = collect(docker, request)
    assert request == before
    assert len(result["containers"]) == 9
    assert "DO_NOT_EXPORT" not in json.dumps(result)
    assert "ALSO_PRIVATE" not in json.dumps(result)
    assert result["containers"][0]["restart_count"] == 3
    assert len(calls) == 19  # Daemon identity and two reads of nine exact IDs.
    assert all(c[0] in {"info", "container"} for c in calls)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_automatic_discovery_uses_project_and_service_then_normal_validator(
    ambiguous: bool,
) -> None:
    source, _, records, _ = fixture()
    commands: list[list[str]] = []

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        args = list(arguments)
        commands.append(args)
        if args[:2] == ["container", "ls"]:
            assert "label=com.docker.compose.project=existing-discovery" in args
            service = next(
                a.split("=", 2)[2]
                for a in args
                if a.startswith("label=com.docker.compose.service=")
            )
            ids = [
                k
                for k, v in records.items()
                if v["Config"]["Labels"]["com.docker.compose.service"] == service
            ]
            return ("\n".join(ids + ids if ambiguous else ids)).encode()
        assert payload is None
        return json.dumps(source.json(*args)).encode()

    docker = Docker(source.project, INSTALLATION, "test-engine", executor=execute)
    if ambiguous:
        with pytest.raises(ValueError, match="ROLE_AMBIGUOUS"):
            discover(docker)
    else:
        result = discover(docker)
        assert len(result["containers"]) == 9
        assert "DO_NOT_EXPORT" not in json.dumps(result)
        assert sum(c[:2] == ["container", "ls"] for c in commands) == 9


@pytest.mark.parametrize("writable", [False, True])
def test_own_nested_svid_is_adoptable_only_read_only(writable: bool) -> None:
    docker, request, records, _ = fixture()
    target = next(row for row in request["targets"] if row["role"] == "worker")
    records[target["container_id"]]["Mounts"].append(
        {
            "Type": "volume",
            "Name": "own-svid",
            "Source": "/fixture/svid",
            "Destination": "/run/qwen/svid",
            "RW": writable,
        }
    )
    if writable:
        with pytest.raises(ValueError, match="ASC_INSTALL_INVENTORY_"):
            collect(docker, request)
    else:
        assert len(collect(docker, request)["containers"]) == 9


@pytest.mark.parametrize(
    "destination,variable",
    [
        ("/run/sql-renewal", "SQL_RENEWAL_STATUS_FILE"),
        ("/run/telemetry-renewal", "TELEMETRY_RENEWAL_STATUS_FILE"),
    ],
)
@pytest.mark.parametrize("writable", [False, True])
def test_existing_renewal_reports_are_adopted_only_read_only(
    destination: str, variable: str, writable: bool
) -> None:
    docker, request, records, calls = fixture()
    target = next(row for row in request["targets"] if row["role"] == "api")
    record = records[target["container_id"]]
    record["Mounts"].append(
        {
            "Type": "bind",
            "Source": "/owner/own-public-report",
            "Destination": destination,
            "RW": writable,
        }
    )
    key = "AELEV_ASC_" + variable
    record["Config"]["Env"].append(key + "=" + destination + "/status.json")
    if writable:
        with pytest.raises(ValueError, match="MOUNT_UNSAFE"):
            collect(docker, request)
    else:
        result = collect(docker, request)
        api = next(row for row in result["containers"] if row["role"] == "api")
        assert api["environment"][key] == destination + "/status.json"
        mount = next(row for row in api["mounts"] if row["target"] == destination)
        assert mount["read_only"] is True
        assert all(call[0] in {"info", "container"} for call in calls)


@pytest.mark.parametrize(
    "destination", ["/run/sql-renewal/admin", "/run/telemetry-renewal-admin"]
)
def test_renewal_inventory_does_not_adopt_unknown_adjacent_mounts(
    destination: str,
) -> None:
    docker, request, records, _ = fixture()
    record = records[request["targets"][0]["container_id"]]
    record["Mounts"].append(
        {
            "Type": "bind",
            "Source": "/owner/private",
            "Destination": destination,
            "RW": False,
        }
    )
    with pytest.raises(ValueError, match="MOUNT_UNSAFE"):
        collect(docker, request)


@pytest.mark.parametrize(
    "defect",
    [
        "project",
        "service",
        "image",
        "id",
        "command",
        "writable_secret",
        "socket",
        "privileged",
        "stopped",
        "database",
    ],
)
def test_drift_or_unsafe_runtime_is_not_adopted(defect: str) -> None:
    docker, request, records, _ = fixture()
    record = records[request["targets"][0]["container_id"]]
    if defect in {"project", "service"}:
        record["Config"]["Labels"]["com.docker.compose." + defect] = "foreign"
    elif defect in {"image", "id"}:
        record["Image" if defect == "image" else "Id"] = "changed"
    elif defect == "command":
        record["Config"]["Cmd"] = ["unexpected"]
    elif defect == "writable_secret":
        record["Mounts"][0]["RW"] = True
    elif defect == "socket":
        record["Mounts"][0]["Destination"] = "/var/run/docker.sock"
    elif defect == "privileged":
        record["HostConfig"]["Privileged"] = True
    elif defect == "stopped":
        record["State"]["Running"] = False
    else:
        record["Config"]["Env"] = ["AELEV_ASC_MODE=SERVICE"]
    with pytest.raises(ValueError, match="ASC_INSTALL_INVENTORY_"):
        collect(docker, request)


def test_incomplete_and_duplicate_targets_are_rejected_before_inspection() -> None:
    docker, request, _, calls = fixture()
    request["targets"][-1] = request["targets"][0]
    with pytest.raises(ValueError, match="TARGETS_INVALID"):
        collect(docker, request)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "value",
    [
        "https://user:secret@idp.example",
        "https://idp.example?token=secret",
        "https://idp.example#secret",
    ],
)
def test_credentials_cannot_hide_inside_public_url(value: str) -> None:
    with pytest.raises(ValueError, match="PUBLIC_VALUE_INVALID"):
        public_environment(["AELEV_ASC_OIDC_ISSUER=" + value])


def test_restart_during_the_observation_is_not_a_consistent_snapshot() -> None:
    docker, request, records, _ = fixture()
    count = 0

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        nonlocal count
        assert payload is None
        if arguments[0] == "info":
            return json.dumps({"ID": "test-engine", "OSType": "linux"}).encode()
        assert tuple(arguments[:2]) == ("container", "inspect")
        count += 1
        if count == 10:
            records[request["targets"][0]["container_id"]]["State"][
                "StartedAt"
            ] = "changed"
        return json.dumps(records[arguments[-1]]).encode()

    docker = Docker("existing-discovery", INSTALLATION, "test-engine", executor=execute)
    with pytest.raises(ValueError, match="CHANGED_DURING_READ"):
        collect(docker, request)
