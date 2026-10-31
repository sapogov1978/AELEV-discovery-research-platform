"""Release comparison and per-replica deployment postconditions."""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location(
    "deployment_update", Path(__file__).resolve().parents[1] / "deployment/update.py"
)
assert spec is not None and spec.loader is not None
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)


def container(role: str, image: str, *, running: bool = True) -> dict[str, Any]:
    return {
        "Config": {"Labels": {"com.docker.compose.service": role}},
        "Image": image,
        "State": {
            "Running": running,
            "Status": "running" if running else "exited",
            "ExitCode": 0,
        },
    }


def test_same_head_with_different_history_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="DIFFERENT_MIGRATIONS"):
        update.require_matching_releases(
            {
                "migrator": {"head": "0077", "migrations_sha256": "a"},
                "triage-worker": {"head": "0077", "migrations_sha256": "b"},
            }
        )


def test_physical_namespace_does_not_change_logical_role_checks() -> None:
    own = container("base-screening-api", "selected")
    other = container("advance-screening-api", "unrelated")
    update.check_containers([own, other], {"api": "selected"}, {"api"})


def test_group_compose_config_selects_only_base_screening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = {
        "base-screening-" + role: {"image": "selected"}
        for role in update.DATABASE_ROLES | {"migrator"}
    }
    services["advance-screening-api"] = {"image": "unrelated"}
    calls: list[list[str]] = []

    def run(arguments: list[str]) -> str:
        calls.append(arguments)
        return json.dumps({"services": services})

    monkeypatch.setattr(update, "run", run)
    deployment = update.Deployment(Path("group.env"), Path("group.yml"))
    assert set(deployment.config["services"]) == update.DATABASE_ROLES | {"migrator"}
    assert "group.yml" in calls[0]
    assert "group.env" in calls[0]
    assert deployment.command(["stop", "api"])[-2:] == ["stop", "base-screening-api"]


def test_matching_migrations_allow_compatible_role_specific_images() -> None:
    release = {"head": "0077", "migrations_sha256": "a"}
    update.require_matching_releases({"migrator": release, "api": release})


def test_mutable_tags_are_not_a_deployment_identity() -> None:
    with pytest.raises(RuntimeError, match="MUST_BE_PINNED"):
        update.require_pinned_images({"api": "aelev/base-screening:local"})
    update.require_pinned_images({"api": "sha256:" + "a" * 64})
    update.require_pinned_images({"api": "aelev/base-screening@sha256:" + "b" * 64})


def test_every_replica_must_match_selected_image() -> None:
    with pytest.raises(RuntimeError, match="DIFFERS_FROM_SELECTED"):
        update.check_containers(
            [container("triage-worker", "new"), container("triage-worker", "old")],
            {"triage-worker": "new"},
            {"triage-worker"},
        )


def test_old_successful_migrator_is_not_a_release_gate() -> None:
    with pytest.raises(RuntimeError, match="DIFFERS_FROM_SELECTED"):
        update.check_containers(
            [container("migrator", "old", running=False)],
            {"migrator": "new"},
            {"migrator"},
        )


def test_missing_stopped_or_unhealthy_role_fails_postcheck() -> None:
    for containers in ([], [container("api", "new", running=False)]):
        with pytest.raises(RuntimeError):
            update.check_containers(containers, {"api": "new"}, {"api"})
    unhealthy = container("api", "new")
    unhealthy["State"]["Health"] = {"Status": "unhealthy"}
    with pytest.raises(RuntimeError, match="NOT_READY"):
        update.check_containers([unhealthy], {"api": "new"}, {"api"})


@pytest.mark.parametrize("failure", ["backup", "migration", "none"])
def test_update_orders_gates_and_preserves_running_replicas(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    deployment = object.__new__(update.Deployment)
    deployment.compose = ["compose"]
    identifier = "sha256:" + "a" * 64
    deployment.config = {
        "services": {
            role: {"image": identifier} for role in update.DATABASE_ROLES | {"migrator"}
        }
    }
    before = [
        container("api", "old"),
        container("triage-worker", "old"),
        container("triage-worker", "old"),
    ]
    after = [
        container("api", identifier),
        container("triage-worker", identifier),
        container("triage-worker", identifier),
        container("migrator", identifier, running=False),
    ]
    snapshots = iter([before, after])
    monkeypatch.setattr(deployment, "containers", lambda: next(snapshots))
    calls: list[list[str]] = []
    release = {"head": "0077", "migrations_sha256": "history"}

    def database(action: str) -> dict[str, str]:
        calls.append(["database", action])
        return {
            **release,
            "database_revision": "0076" if action == "preflight" else "0077",
        }

    def run(arguments: list[str]) -> str:
        calls.append(arguments)
        if arguments[:3] == ["docker", "image", "inspect"]:
            return identifier
        if arguments[:2] == ["docker", "run"]:
            return json.dumps(release)
        if "--exit-code-from" in arguments and failure == "migration":
            raise RuntimeError("SIMULATED_MIGRATION_FAILURE")
        return ""

    monkeypatch.setattr(deployment, "database", database)
    monkeypatch.setattr(update, "run", run)
    if failure != "none":
        with pytest.raises(RuntimeError):
            deployment.execute(apply=True, backup_verified=failure != "backup")
        assert not any("--wait" in call for call in calls)
        if failure == "backup":
            assert not any("stop" in call for call in calls)
        return
    deployment.execute(apply=True, backup_verified=True)
    stopped = next(call for call in calls if "stop" in call)
    assert stopped == [
        "compose",
        "stop",
        "base-screening-api",
        "base-screening-triage-worker",
    ]
    started = next(call for call in calls if "--wait" in call)
    assert (
        "base-screening-triage-worker=2" in started
        and "base-screening-api=1" in started
    )
    assert started[-2:] == ["base-screening-api", "base-screening-triage-worker"]
    migrate = next(
        index for index, call in enumerate(calls) if "--exit-code-from" in call
    )
    assert calls.index(["database", "preflight"]) < calls.index(stopped) < migrate
    assert calls.index(["database", "check"]) < calls.index(started)
