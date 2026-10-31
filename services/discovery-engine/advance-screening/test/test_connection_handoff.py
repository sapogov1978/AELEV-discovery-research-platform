"""Connection snapshots and durable training placement, not model quality."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from test_learning_cycle import setup_cycle

from advance_screening import qwen, trainer
from advance_screening import worker as worker_module
from advance_screening.installation_files import atomic
from advance_screening.learning_bridge import LearningBridge
from advance_screening.learning_cycle import BINDING
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.repository import Repository
from advance_screening.training_corpus import TrainingBlocked
from advance_screening.training_protocol import read as read_protocol
from advance_screening.training_protocol import write


def descriptor(host: str = "old.example.test") -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "transport": "https-mtls",
        "model_digest": "model",
        "installation_id": "own-installation",
        "url": "https://" + host,
    }


def connection_file(root: Path, value: dict[str, Any]) -> None:
    atomic(root / "connection.json", json.dumps(value).encode())


def test_client_keeps_one_snapshot_but_detects_next_generation(tmp_path: Path) -> None:
    connection_file(tmp_path, descriptor())
    old = qwen.ModelClient(tmp_path, "model")
    connection_file(tmp_path, descriptor("new.example.test"))
    assert not old.configuration_current()
    assert old.descriptor == descriptor()
    assert qwen.ModelClient(tmp_path, "model").descriptor == descriptor(
        "new.example.test"
    )


@pytest.mark.parametrize(
    "change", ["missing", "oversized", "symlink", "malformed", "owner", "fifo"]
)
def test_invalid_generation_is_never_a_stale_or_local_fallback(
    tmp_path: Path, change: str
) -> None:
    connection_file(tmp_path, descriptor())
    client = qwen.ModelClient(tmp_path, "model")
    path = tmp_path / "connection.json"
    if change == "missing":
        path.unlink()
    elif change == "fifo":
        import os

        path.unlink()
        os.mkfifo(path)
    elif change == "symlink":
        path.unlink()
        path.symlink_to(tmp_path / "absent")
    elif change == "oversized":
        atomic(path, b" " * 65537)
    elif change == "malformed":
        atomic(path, b"{")
    else:
        connection_file(tmp_path, {**descriptor(), "owner": "foreign"})
    with pytest.raises(ModelUnavailable, match="CONNECTION_CONFIGURATION"):
        client.configuration_current()


def test_worker_reloads_between_jobs_even_during_model_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection_file(tmp_path, descriptor())
    created: list[qwen.QwenScreener] = []

    def initialize(self: qwen.QwenScreener, _path: Path, _digest: str) -> None:
        self.client = qwen.ModelClient(tmp_path, "model")
        self.bundle_digest = "release"
        self.model_ref = "synthetic"
        self.classifier = self
        self.info = {}
        created.append(self)

    monkeypatch.setattr(qwen.QwenScreener, "__init__", initialize)
    monkeypatch.setattr(
        qwen.QwenScreener,
        "ready",
        Mock(side_effect=ModelUnavailable("ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE")),
    )
    monkeypatch.setattr(worker_module, "presence", Mock())
    repository = Mock()
    result = Mock()
    result.mappings.return_value.one_or_none.return_value = None
    connection = Mock()
    connection.execute.return_value = result
    repository.engine.connect.return_value = nullcontext(connection)
    worker = worker_module.Worker(repository, Path("unused"), "release")
    worker.screener = qwen.QwenScreener(Path("unused"), "release")
    previous = worker.screener
    worker.next_load = float("inf")
    worker.queue = Mock()
    connection_file(tmp_path, descriptor("new.example.test"))
    assert not worker.once()
    assert len(created) == 2 and worker.screener is not previous
    assert worker.screener.client.descriptor["url"] == "https://new.example.test"
    assert previous.client.descriptor["url"] == "https://old.example.test"
    worker.queue.claim.assert_not_called()
    worker.queue.fail.assert_not_called()
    repository.processes.work.assert_not_called()


def test_trainer_reconstructs_pinned_endpoint_after_restart_without_current_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from advance_screening.remote_learning import RemoteLearningBridge

    binding = {
        "owner": "advance-screening",
        "schema_version": 1,
        "kind": "https-mtls",
        "descriptor": descriptor(),
    }
    repository = Mock()
    connection = Mock()
    connection.execute.return_value.scalars.return_value.all.return_value = [binding]
    repository.engine.connect.side_effect = lambda: nullcontext(connection)
    monkeypatch.setenv("AELEV_ASC_QWEN_ROOT", str(tmp_path))
    bridge = RemoteLearningBridge.__new__(RemoteLearningBridge)
    bridge.root, bridge.descriptor = tmp_path, descriptor()
    factory = Mock(return_value=bridge)
    monkeypatch.setattr(trainer, "RemoteLearningBridge", factory)

    def learning_cycle(
        _repository: object, bridge: RemoteLearningBridge, *_: object
    ) -> SimpleNamespace:
        return SimpleNamespace(bridge=bridge)

    monkeypatch.setattr(trainer, "LearningCycle", learning_cycle)
    restored = trainer.Trainer(repository).configured_cycle()
    assert restored.bridge.binding == binding
    assert factory.call_args.kwargs["descriptor"] == descriptor()
    assert not (tmp_path / "connection.json").exists()


def test_bridge_binding_never_persists_inline_secrets(tmp_path: Path) -> None:
    from advance_screening.remote_learning import RemoteLearningBridge

    bridge = RemoteLearningBridge.__new__(RemoteLearningBridge)
    bridge.root = tmp_path
    bridge.descriptor = {**descriptor(), "api_key": "synthetic-private-never-persist"}
    assert "synthetic-private" not in json.dumps(bridge.binding)


def test_cycle_pins_connection_before_dispatch_and_preserves_it_in_rollback(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    assert not cycle.advance(job)
    with repository.engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT checkpoint,plan_digest FROM stage_training_cycle "
                    "WHERE job_id=:job_id"
                ),
                job,
            )
            .mappings()
            .one()
        )
    assert row["checkpoint"][BINDING] == cycle.bridge.binding
    cycle.rollback(job, row["plan_digest"], "ASC_TEST_ROLLBACK")
    with repository.engine.connect() as connection:
        checkpoint = connection.execute(
            text("SELECT checkpoint FROM stage_training_cycle WHERE job_id=:job_id"),
            job,
        ).scalar_one()
    assert checkpoint[BINDING] == cycle.bridge.binding
    assert checkpoint["reason"] == "ASC_TEST_ROLLBACK"


def test_native_result_cannot_replace_the_placement_pin(
    repository: Repository, tmp_path: Path
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    assert not cycle.advance(job)
    assert not cycle.advance(job)
    with repository.engine.connect() as connection:
        sha = connection.execute(
            text("SELECT plan_digest FROM stage_training_cycle WHERE job_id=:job_id"),
            job,
        ).scalar_one()
    result = {
        "owner": "advance-screening",
        "job_id": job["job_id"],
        "plan_digest": sha,
        "state": "STARTED",
        BINDING: {"kind": "foreign"},
    }
    write(cycle.bridge.results / (job["job_id"] + ".json"), result)
    assert not cycle.advance(job)
    with repository.engine.connect() as connection:
        checkpoint = connection.execute(
            text("SELECT checkpoint FROM stage_training_cycle WHERE job_id=:job_id"),
            job,
        ).scalar_one()
    assert checkpoint[BINDING] == cycle.bridge.binding
    assert checkpoint["state"] == "STARTED"


def test_restart_uses_checkpoint_not_changed_environment(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    assert not cycle.advance(job)
    current = tmp_path / "current"
    connection_file(current, descriptor("new.example.test"))
    monkeypatch.setenv("AELEV_ASC_QWEN_ROOT", str(current))
    monkeypatch.setenv("AELEV_ASC_MODEL_FILE", str(tmp_path / "release.json"))
    monkeypatch.setenv("AELEV_ASC_MODEL_DIGEST", cycle.baseline_digest)
    restored = trainer.Trainer(repository).configured_cycle()
    assert isinstance(restored.bridge, LearningBridge)
    assert restored.bridge.binding == cycle.bridge.binding
    assert not (current / "requests").exists()
    assert (
        read_protocol(cycle.bridge.requests / "owner.json")["owner"]
        == "advance-screening"
    )


def test_wrong_component_cannot_receive_an_existing_cycle(
    repository: Repository,
    tmp_path: Path,
) -> None:
    cycle, job = setup_cycle(repository, tmp_path)
    assert not cycle.advance(job)
    original = cycle.bridge
    other = tmp_path / "other"
    for name in ("requests", "results"):
        (other / name).mkdir(parents=True)
        write(other / name / "owner.json", {"owner": "advance-screening"})
    cycle.bridge = LearningBridge(other / "requests", other / "results")
    with pytest.raises(TrainingBlocked, match="COMPONENT_BINDING_CHANGED"):
        cycle.advance(job)
    assert not (other / "requests" / (job["job_id"] + ".json")).exists()
    assert not (original.requests / (job["job_id"] + ".json")).exists()
