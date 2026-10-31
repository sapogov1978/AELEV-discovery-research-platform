"""Outbox-local health proof tests."""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.exc import OperationalError

from discovery_scope import publisher
from discovery_scope.publisher import mark_health


def test_outbox_health_marks_private_process_file(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    mark_health(path)
    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    os.utime(path, (1, 1))
    mark_health(path)
    assert path.stat().st_mtime > 1


def test_outbox_health_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.touch()
    link = tmp_path / "heartbeat"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="DSC_OUTBOX_HEALTH_PATH_INVALID"):
        mark_health(link)


def test_outbox_reconnects_after_database_process_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StopLoop(Exception):
        pass

    class FakeEngine:
        def __init__(self) -> None:
            self.disposed = 0

        def dispose(self) -> None:
            self.disposed += 1

    class FakeRepository:
        def __init__(self, fail: bool) -> None:
            self.fail = fail
            self.engine = FakeEngine()
            self.verified = 0

        def verify_schema(self) -> None:
            self.verified += 1

        def heartbeat(self, role: str) -> None:
            assert role == "outbox"
            if self.fail:
                raise OperationalError("SELECT 1", {}, Exception("connection lost"))

        def next_outbox(self) -> None:
            raise StopLoop

    repositories = [FakeRepository(True), FakeRepository(False)]
    sleeps: list[float] = []
    health_marks: list[bool] = []

    class FakeProducer:
        def poll(self, timeout: float) -> None:
            assert timeout == 0

    producer = FakeProducer()

    def producer_factory(configuration: dict[str, object]) -> FakeProducer:
        assert configuration == {}
        return producer

    kafka = cast(
        Any,
        SimpleNamespace(
            Producer=producer_factory,
            KafkaError=RuntimeError,
        ),
    )

    def repository_factory(url: str) -> FakeRepository:
        assert url == "postgresql://owner"
        return repositories.pop(0)

    def fake_database_url() -> str:
        return "postgresql://owner"

    def fake_configuration() -> dict[str, object]:
        return {}

    def fake_import_module(name: str) -> Any:
        assert name == "confluent_kafka"
        return kafka

    def fake_mark_health() -> None:
        health_marks.append(True)

    monkeypatch.setattr(publisher, "Repository", repository_factory)
    monkeypatch.setattr(publisher, "database_url", fake_database_url)
    monkeypatch.setattr(publisher, "configuration", fake_configuration)
    monkeypatch.setattr(publisher, "import_module", fake_import_module)
    monkeypatch.setattr(publisher, "mark_health", fake_mark_health)
    monkeypatch.setattr(publisher.time, "sleep", sleeps.append)
    first, second = repositories

    with pytest.raises(StopLoop):
        publisher.run()

    assert first.verified == 1
    assert first.engine.disposed == 1
    assert second.verified == 1
    assert sleeps == [publisher.DATABASE_RETRY_SECONDS]
    assert health_marks == [True, True]
