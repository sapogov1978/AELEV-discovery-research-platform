"""The public action uses only exact installed readers and our fixed helper."""

from __future__ import annotations

import copy
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan

from advance_screening import installation_compute_connect_operator as operator
from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan
from advance_screening.json_codec import encode

IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def fixture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    plan = Plan.model_validate(public_plan())
    docker = Mock(
        spec=Docker, project=plan.control.project, installation_id=plan.installation_id
    )

    def resource_name(role: str) -> str:
        return plan.control.project + "_" + role

    docker.resource_name.side_effect = resource_name
    docker.image.return_value = IMAGE
    docker.json.return_value = {"ID": "isolated-engine"}
    rows: dict[str, Any] = {}
    for role in ("worker", "trainer"):
        name = plan.control.project + "-advance-screening-" + role + "-1"
        rows[name] = {
            "Id": ("1" if role == "worker" else "2") * 64,
            "Name": "/" + name,
            "Image": IMAGE,
            "Config": {
                "Labels": {
                    "io.aelev.owner": "advance-screening",
                    "io.aelev.installation": plan.installation_id,
                    "io.aelev.project": plan.control.project,
                    "com.docker.compose.project": plan.control.project,
                    "com.docker.compose.service": "advance-screening-" + role,
                },
                "Env": [
                    "AELEV_ASC_QWEN_ROOT=/run/qwen",
                    "AELEV_ASC_MODEL_FILE=/run/model/qwen-review.json",
                    "AELEV_ASC_ENVIRONMENT=" + plan.environment,
                    "AELEV_ASC_MODEL_DIGEST=sha256:" + "b" * 64,
                ],
            },
            "Mounts": [
                {"Type": "volume", "Name": source, "Destination": target, "RW": False}
                for source, target in (
                    (plan.control.project + "_qwen-client", "/run/qwen"),
                    (plan.agent_project("control") + "_svid", "/run/qwen/svid"),
                    (plan.control.project + "_model-release", "/run/model"),
                )
            ],
            "HostConfig": {
                "Mounts": [
                    {"Target": "/run/qwen", "VolumeOptions": {"Subpath": "qwen"}}
                ]
            },
        }
    image = {"Id": IMAGE, "Config": {"Labels": {"io.aelev.asc.compute-binding": "1"}}}

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        return (
            image
            if kind == "image"
            else next((row for row in rows.values() if row["Id"] == name), None)
        )

    docker.inspect.side_effect = inspect

    def predecessor(role: str) -> str:
        name = plan.control.project + "-advance-screening-" + role + "-1"
        if name not in rows:
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_MISSING")
        return rows[name]["Id"]

    docker.predecessor_id.side_effect = predecessor
    result = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "code": "ASC_INSTALL_COMPUTE_CONNECTION_APPLIED",
        "binding_applied": True,
        "model_ready": False,
        "inference_requested": False,
        "queue_resumed": False,
    }
    docker.task.return_value = encode(result)

    def operation(*_: object) -> nullcontext[None]:
        return nullcontext()

    monkeypatch.setattr(operator, "operation", operation)
    return dict(plan=plan, docker=docker, rows=rows, image=image, result=result)


def run(fixture: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    return operator.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "compute-connect",
            "plan": fixture["plan"].public(),
        },
        fixture["docker"],
        "isolated-engine",
        tmp_path,
    )


def test_one_fixed_helper_no_recovery_or_model_start(
    fixture: dict[str, Any], tmp_path: Path
) -> None:
    assert run(fixture, tmp_path) == fixture["result"]
    arguments = fixture["docker"].task.call_args.kwargs
    assert arguments["module"] == "advance_screening.installation_compute_connection"
    assert arguments["network_role"] == "access"
    assert arguments["volumes"][0][2:] == ("/run/secrets/database", True)
    assert arguments["volumes"][2][1:] == (
        "qwen-client",
        "/var/lib/aelev-asc-client",
        False,
    )
    fixture["docker"].volume.assert_not_called()
    fixture["docker"].runtime_oneshot.assert_not_called()


def test_exact_compose_identity_not_friendly_name_selects_reader(
    fixture: dict[str, Any], tmp_path: Path
) -> None:
    next(iter(fixture["rows"].values()))["Name"] = "/renamed-owned-worker"
    assert run(fixture, tmp_path) == fixture["result"]
    assert {
        call.args[0] for call in fixture["docker"].predecessor_id.call_args_list
    } == {"worker", "trainer"}


def test_ambiguous_role_cannot_select_one_arbitrary_reader(
    fixture: dict[str, Any], tmp_path: Path
) -> None:
    fixture["docker"].predecessor_id.side_effect = ValueError(
        "ASC_INSTALL_INVENTORY_ROLE_AMBIGUOUS"
    )
    with pytest.raises(ValueError, match="ROLE_AMBIGUOUS"):
        run(fixture, tmp_path)
    fixture["docker"].task.assert_not_called()


@pytest.mark.parametrize(
    "defect",
    ["capability", "volume", "subpath", "scope", "environment", "digest", "missing"],
)
def test_unverified_reader_rejected_before_child(
    fixture: dict[str, Any], tmp_path: Path, defect: str
) -> None:
    name = fixture["plan"].control.project + "-advance-screening-trainer-1"
    row = fixture["rows"][name]
    if defect == "capability":
        fixture["image"]["Config"]["Labels"].clear()
    elif defect == "volume":
        row["Mounts"][0]["RW"] = True
    elif defect == "subpath":
        row["HostConfig"]["Mounts"][0]["VolumeOptions"]["Subpath"] = "foreign"
    elif defect == "scope":
        row["Config"]["Labels"]["io.aelev.installation"] = "foreign"
    elif defect == "environment":
        row["Config"]["Env"][2] = "AELEV_ASC_ENVIRONMENT=production"
    elif defect == "digest":
        row["Config"]["Env"][3] = "AELEV_ASC_MODEL_DIGEST=sha256:" + "c" * 64
    else:
        del fixture["rows"][name]
    with pytest.raises(ValueError, match="COMPUTE_CONNECTION_"):
        run(fixture, tmp_path)
    fixture["docker"].task.assert_not_called()


def test_replaced_reader_is_not_accepted_as_same_fingerprint(
    fixture: dict[str, Any], tmp_path: Path
) -> None:
    rows = copy.deepcopy(fixture["rows"])
    original = fixture["docker"].task.return_value

    def task(**_: Any) -> bytes:
        next(iter(fixture["rows"].values()))["Id"] = "3" * 64
        return original

    fixture["docker"].task.side_effect = task
    with pytest.raises(ValueError, match="CONSUMERS_CHANGED"):
        run(fixture, tmp_path)
    assert rows != fixture["rows"]
