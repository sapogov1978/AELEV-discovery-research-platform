from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from base_screening import policy_projection_runtime as runtime


class FakeMessage:
    def __init__(self, topic: str, offset: int) -> None:
        self._topic = topic
        self._offset = offset

    def topic(self) -> str:
        return self._topic

    def partition(self) -> int:
        return 0

    def offset(self) -> int:
        return self._offset

    def value(self) -> bytes:
        return self._topic.encode()

    def error(self) -> None:
        return None


def test_localization_waits_for_its_causal_policy_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    localization = FakeMessage(runtime.LOCALIZATION_RESULT_TOPIC, 1)
    publication = FakeMessage(runtime.PUBLISHED_TOPIC, 2)
    messages = iter((localization, publication))

    class FakeConsumer:
        def __init__(self, _configuration: dict[str, object]) -> None:
            self.paused: list[object] = []
            self.resumed: list[object] = []
            self.committed: list[FakeMessage] = []

        def subscribe(self, topics: list[str]) -> None:
            assert topics == [
                runtime.PUBLISHED_TOPIC,
                runtime.LOCALIZATION_RESULT_TOPIC,
                runtime.PUBLISHED_TOPIC_V4,
                runtime.LOCALIZATION_RESULT_TOPIC_V4,
            ]

        def poll(self, _timeout: float) -> FakeMessage:
            try:
                return next(messages)
            except StopIteration as error:
                raise RuntimeError("test complete") from error

        def pause(self, partitions: list[object]) -> None:
            self.paused.extend(partitions)

        def resume(self, partitions: list[object]) -> None:
            self.resumed.extend(partitions)

        def commit(self, *, message: FakeMessage, asynchronous: bool) -> None:
            assert asynchronous is False
            self.committed.append(message)

        def close(self) -> None:
            return None

    consumer = FakeConsumer({})
    localization_attempts = 0

    def consumer_factory(_configuration: dict[str, object]) -> FakeConsumer:
        return consumer

    def accept_localization(*_args: Any, **_kwargs: Any) -> None:
        nonlocal localization_attempts
        localization_attempts += 1
        if localization_attempts == 1:
            raise ValueError("POLICY_LOCALIZATION_SNAPSHOT_MISSING")

    def accept_publication(*_args: Any, **_kwargs: Any) -> None:
        return None

    def ignore_signal(_signal: int, _handler: object) -> None:
        return None

    def quarantine(*_args: Any) -> None:
        return None

    monkeypatch.setattr(runtime, "Consumer", consumer_factory)
    monkeypatch.setattr(runtime, "accept_localization_provided", accept_localization)
    monkeypatch.setattr(runtime, "accept_policy_published", accept_publication)
    monkeypatch.setattr(runtime.signal, "signal", ignore_signal)
    repository = SimpleNamespace(_engine=object(), quarantine=quarantine)

    with pytest.raises(RuntimeError, match="test complete"):
        runtime.consume_policy_projections(repository, {})  # type: ignore[arg-type]

    assert localization_attempts == 2
    assert consumer.committed == [localization, publication]
    assert len(consumer.paused) == len(consumer.resumed) == 1
