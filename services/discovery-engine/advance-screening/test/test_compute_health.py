"""Health polls only this process generation's local heartbeat."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from advance_screening.compute_health import check


@pytest.mark.parametrize("state", ["READY", "BLOCKED_MEMORY", "STARTING", "TRAINING"])
def test_waiting_compute_is_live_without_model_readiness(
    tmp_path: Path, state: str
) -> None:
    launch = {"owner": "advance-screening", "run_id": "current-generation"}
    status = {
        **launch,
        "state": state,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    (tmp_path / "launch.json").write_text(json.dumps(launch))
    (tmp_path / "status.json").write_text(json.dumps(status))
    before = (tmp_path / "status.json").read_bytes()
    check(tmp_path)
    assert (tmp_path / "status.json").read_bytes() == before


@pytest.mark.parametrize("bad", ["owner", "run_id", "stale", "future", "stopped"])
def test_restart_does_not_inherit_previous_process_health(
    tmp_path: Path, bad: str
) -> None:
    launch = {"owner": "advance-screening", "run_id": "current-generation"}
    status = {**launch, "state": "READY", "updated_at": datetime.now(UTC).isoformat()}
    if bad in {"owner", "run_id"}:
        status[bad] = "different"
    elif bad == "stopped":
        status["state"] = "STOPPED"
    else:
        status["updated_at"] = (
            datetime.now(UTC) + timedelta(seconds=60 if bad == "future" else -60)
        ).isoformat()
    (tmp_path / "launch.json").write_text(json.dumps(launch))
    (tmp_path / "status.json").write_text(json.dumps(status))
    with pytest.raises(ValueError):
        check(tmp_path)


def test_health_probe_has_no_application_database_or_network_imports() -> None:
    import ast

    source = (
        Path(__file__).resolve().parents[1] / "src/advance_screening/compute_health.py"
    )
    imports = {
        node.module.split(".")[0]
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name.split(".")[0]
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert imports <= {"__future__", "json", "sys", "datetime", "pathlib"}
