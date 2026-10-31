"""Docker downtime cannot stop PKI; revoke/scope drift cannot renew an approval."""

from __future__ import annotations

import hashlib
import json
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_egress_cycle as cycle  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
IMAGE = "sha256:" + "a" * 64
PROVIDER = "sha256:" + "b" * 64


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    cache, source, status, agents, operator = (
        tmp_path / n for n in ("cache", "source", "status", "agents", "operator")
    )
    artifacts.owner_root(cache)
    for directory in (source, status, agents, operator):
        directory.mkdir(mode=0o700)
    (source / "ca.crt").write_bytes(b"fixture-public-ca")
    (source / "client.crt").write_bytes(b"fixture-public-leaf")
    files = {n: ("# preserved original " + n).encode() for n in cycle.packages.MODULES}
    release = hashlib.sha256(
        b"".join(n.encode() + files[n] for n in cycle.packages.MODULES)
    ).hexdigest()
    original = operator / ("runtime-" + release)
    original.mkdir(mode=0o700)
    for name, content in files.items():
        (original / name).write_bytes(content)
    label = (
        "com.aelev.egress-renewal."
        + hashlib.sha256(str(operator).encode()).hexdigest()[:16]
    )
    definition = agents / (label + ".plist")
    definition.write_bytes(
        plistlib.dumps(
            {
                "Label": label,
                "ProgramArguments": [
                    sys.executable,
                    str(original / "renewal.py"),
                    "once",
                    "--state-directory",
                    str(operator),
                ],
                "StartInterval": 60,
                "RunAtLoad": True,
            }
        )
    )
    definition.chmod(0o600)
    client = Mock(
        spec=RecoveryOperator,
        cache=cache,
        project="fixture",
        daemon="fixture-engine",
        system="Darwin",
        endpoint="unix:///fixture/docker.sock",
        docker="/usr/bin/docker",
    )
    exported = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "code": "ASC_INSTALL_EGRESS_BINDING_PREPARED",
        "identity": "spiffe://fixture.test/advance",
        "ca_sha256": hashlib.sha256((source / "ca.crt").read_bytes()).hexdigest(),
        "project": client.project,
        "daemon_id": client.daemon,
        "image_id": IMAGE,
        "preparation_sha256": "c" * 64,
        "configuration_sha256": "d" * 64,
        "source_paths": {"egress": str(source), "egress-status": str(status)},
        "installation_ready": False,
        "queue_resumed": False,
    }
    public = {
        "owner": "public-egress-gateway",
        "schema_version": 1,
        "code": "EGRESS_RENEWAL_BINDING_VERIFIED",
        "identity": exported["identity"],
        "ca_sha256": exported["ca_sha256"],
        "scope_sha256": "e" * 64,
        "certificate_path": str(source / "client.crt"),
        "ca_path": str(source / "ca.crt"),
        "status_path": str(status / "status.json"),
    }
    package, marker = cycle.packages.location(client, INSTALLATION, PROVIDER)
    package.mkdir(mode=0o700)
    contents = {n: b"# fixture public reader" for n in cycle.packages.MODULES}
    contents["renewal.sha256"] = "".join(
        hashlib.sha256(contents[n]).hexdigest() + "  " + n + "\n"
        for n in cycle.packages.MODULES
    ).encode()
    for name, content in contents.items():
        (package / name).write_bytes(content)
    artifacts.save(
        package / "release.json",
        {
            **marker,
            "files": {n: hashlib.sha256(v).hexdigest() for n, v in contents.items()},
        },
    )
    monkeypatch.setattr(
        cycle.packages, "acquire", Mock(return_value=(PROVIDER, package, {}))
    )
    describe = Mock(return_value=public)
    monkeypatch.setattr(cycle.binding, "describe", describe)
    monkeypatch.setattr(cycle.binding, "agents_directory", lambda: agents)
    receipt = cycle.binding.prepare(exported, client, INSTALLATION, PROVIDER)
    root = cache / ("egress-binding-" + INSTALLATION)
    path = next(root.glob("generation-*/binding.json"))
    order: list[str] = []
    failed, unavailable = [False], [False]
    helpers: list[dict[str, Any]] = []
    packets: list[dict[str, Any]] = []

    def command(*args: str) -> bytes:
        order.append("docker:" + args[0])
        if unavailable[0]:
            raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")
        if args[0] == "info":
            return client.daemon.encode()
        if args[:2] == ("image", "inspect"):
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {"Labels": {"io.aelev.asc.egress-delivery": "1"}},
                }
            ).encode()
        if args[:2] == ("volume", "inspect"):
            role = args[2].removeprefix(client.project + "_")
            return json.dumps(
                {
                    "Driver": "local",
                    "Scope": "local",
                    "Options": None,
                    "Labels": {
                        "io.aelev.owner": "advance-screening",
                        "io.aelev.project": client.project,
                        "io.aelev.installation": INSTALLATION,
                        "io.aelev.role": role,
                    },
                }
            ).encode()
        if args[0] == "ps":
            return "".join(h["Id"] + "\n" for h in helpers).encode()
        assert args[:2] == ("container", "inspect")
        return json.dumps(helpers[0]).encode()

    client.command.side_effect = command

    def runner(args: list[str], payload: bytes, timeout: float | None) -> bytes:
        assert timeout == 60 and "--name" in args and "--rm" in args
        assert args[args.index("--network") + 1] == "none"
        assert args.count("--mount") == 2 and not any("type=bind" in a for a in args)
        packets.append(json.loads(payload))
        order.append("deliver")
        return json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": INSTALLATION,
                "code": "ASC_INSTALL_EGRESS_DELIVERY_VERIFIED",
                "rights_changed": False,
                "queue_resumed": False,
            }
        ).encode()

    client.runner = Mock(side_effect=runner)

    def renew(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        order.append("renew")
        assert args == [
            sys.executable,
            str(original / "renewal.py"),
            "once",
            "--state-directory",
            str(operator),
        ]
        assert "timeout" not in kwargs
        artifacts.save(
            status / "status.json",
            {
                "schema_version": 1,
                "healthy": not failed[0],
                "checked_at": time.time(),
                "code": "APPROVAL_REVOKED" if failed[0] else "READY",
            },
        )
        return subprocess.CompletedProcess(
            args, int(failed[0]), b"", b"fixture private output"
        )

    renewal = Mock(side_effect=renew)
    monkeypatch.setattr(cycle.delivery.subprocess, "run", renewal)
    return dict(
        client=client,
        path=path,
        receipt=receipt,
        order=order,
        failed=failed,
        unavailable=unavailable,
        describe=describe,
        public=public,
        renewal=renewal,
        packets=packets,
        helpers=helpers,
        source=source,
        original=original,
        package=package,
        definition=definition,
    )


def run(data: dict[str, Any]) -> dict[str, Any]:
    return cycle.run(data["path"], data["client"])


def test_offline_renewal_precedes_docker_and_recovers_after_downtime(
    fixture: dict[str, Any],
) -> None:
    fixture["unavailable"][0] = True
    for _ in range(2):
        fixture["order"].clear()
        state = run(fixture)
        assert state["renewal_succeeded"] and not state["delivery_succeeded"]
        assert fixture["order"] == ["renew", "docker:info"]
    fixture["unavailable"][0] = False
    state = run(fixture)
    assert state["phase"] == "COMPLETE" and state["delivery_succeeded"]
    assert fixture["renewal"].call_count == 3 and len(fixture["packets"]) == 1
    assert state["last_failure_stage"] == "DELIVERY"
    assert state["queue_resumed"] is False and state["rights_changed"] is False


@pytest.mark.parametrize(
    "case", ["revoke", "scope", "identity", "ca", "path", "reader", "module", "trust"]
)
def test_changed_approval_or_source_delivers_negative_only(
    fixture: dict[str, Any], case: str
) -> None:
    if case == "revoke":
        fixture["describe"].side_effect = ValueError(
            "ASC_INSTALL_EGRESS_APPROVAL_REVOKED"
        )
    elif case in {"scope", "identity", "ca", "path"}:
        key = {
            "scope": "scope_sha256",
            "identity": "identity",
            "ca": "ca_sha256",
            "path": "status_path",
        }[case]
        fixture["public"][key] += "changed"
    elif case == "reader":
        (fixture["package"] / "renewal.py").write_bytes(b"changed")
    elif case == "module":
        (fixture["original"] / "renewal.py").write_bytes(b"changed")
    else:
        (fixture["source"] / "ca.crt").write_bytes(b"changed")
    state = run(fixture)
    assert not state["renewal_succeeded"] and state["delivery_succeeded"]
    assert not fixture["renewal"].called
    packet = fixture["packets"][0]
    assert (
        packet["certificate_base64"] is None
        and packet["client_status"]["healthy"] is False
    )
    assert packet["client_status"]["stage"] == (
        "RENEWAL" if case in {"module", "trust"} else "GUARD"
    )


def test_operator_failure_never_reuses_old_healthy_result(
    fixture: dict[str, Any],
) -> None:
    assert run(fixture)["renewal_succeeded"]
    fixture["failed"][0] = True
    state = run(fixture)
    assert not state["renewal_succeeded"] and state["delivery_succeeded"]
    assert fixture["packets"][-1]["certificate_base64"] is None
    assert state["renewal_code"] == "APPROVAL_REVOKED"


def test_installation_lock_delays_delivery_not_original_renewal(
    fixture: dict[str, Any],
) -> None:
    with artifacts.instance_lock(fixture["client"].cache, "control-installation.lock"):
        state = run(fixture)
    assert (
        state["renewal_succeeded"] and state["delivery_code"] == "EGRESS_DELIVERY_BUSY"
    )
    assert fixture["order"] == ["renew"] and not fixture["client"].runner.called
    assert run(fixture)["phase"] == "COMPLETE"


def test_active_task_can_keep_older_immutable_generation(
    fixture: dict[str, Any],
) -> None:
    root = fixture["path"].parent.parent
    previous, _ = cycle.binding.current(root)
    later = {
        **fixture["receipt"],
        "binding": {**fixture["receipt"]["binding"], "configuration_sha256": "f" * 64},
    }
    cycle.binding.select(root, later, previous)
    assert cycle.load(fixture["path"], fixture["client"])[0] == fixture["receipt"]
    assert run(fixture)["phase"] == "COMPLETE"


def test_receipt_or_owner_drift_has_no_side_effect(fixture: dict[str, Any]) -> None:
    fixture["path"].write_bytes(fixture["path"].read_bytes() + b" ")
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        run(fixture)
    assert not fixture["renewal"].called and not fixture["client"].command.called


def helper(data: dict[str, Any], operation: str) -> dict[str, Any]:
    client = data["client"]
    name = client.project + "-asc-egress-delivery-" + INSTALLATION.replace("-", "")
    return {
        "Id": "f" * 64,
        "Name": "/" + name,
        "Image": IMAGE,
        "Config": {
            "User": "10001:10001",
            "Entrypoint": ["python"],
            "Cmd": ["-m", "advance_screening.installation_egress_delivery"],
            "Labels": {
                "io.aelev.owner": "advance-screening",
                "io.aelev.project": client.project,
                "io.aelev.installation": INSTALLATION,
                "io.aelev.role": "egress-delivery",
                "io.aelev.egress.operation": operation,
            },
        },
        "HostConfig": {
            "ReadonlyRootfs": True,
            "NetworkMode": "none",
            "AutoRemove": True,
            "RestartPolicy": {"Name": "no"},
        },
        "Mounts": [
            {
                "Type": "volume",
                "Name": client.project + "_" + r,
                "Destination": "/var/lib/aelev-" + r,
                "RW": True,
            }
            for r in ("egress", "egress-status")
        ],
    }


@pytest.mark.parametrize("foreign", [False, True])
def test_observation_timeout_never_stops_or_duplicates_existing_helper(
    fixture: dict[str, Any], foreign: bool
) -> None:
    runner = fixture["client"].runner
    original = runner.side_effect
    runner.side_effect = subprocess.TimeoutExpired(["docker", "run"], 60)
    state = run(fixture)
    assert state["renewal_succeeded"] and not state["delivery_succeeded"]
    assert state["delivery_code"] == "EGRESS_OBSERVATION_TIMEOUT"
    operation = state["delivery_operation_sha256"]
    shell = helper(fixture, operation)
    if foreign:
        shell["Config"]["Labels"]["io.aelev.installation"] = "foreign"
    fixture["helpers"].append(shell)
    runner.side_effect = original
    state = run(fixture)
    assert state["renewal_succeeded"] and not state["delivery_succeeded"]
    assert state["delivery_code"] == (
        "EGRESS_DELIVERY_SCOPE_CHANGED" if foreign else "EGRESS_DELIVERY_PENDING"
    )
    assert runner.call_count == 1 and fixture["renewal"].call_count == 2
    fixture["helpers"].clear()  # Docker's own --rm has completed; never remove it here.
    assert run(fixture)["phase"] == "COMPLETE"
    assert runner.call_count == 2
    assert not any(
        a[0] in {"stop", "kill", "rm", "restart"}
        for a, _ in fixture["client"].command.call_args_list
    )


def test_private_exception_text_is_not_persisted(fixture: dict[str, Any]) -> None:
    fixture["describe"].side_effect = OSError(
        "fixture private credentials /private/path"
    )
    state = run(fixture)
    assert state["renewal_code"] == "EGRESS_CYCLE_UNCONFIRMED"
    assert "private credentials" not in json.dumps(state) + json.dumps(
        fixture["packets"]
    )
