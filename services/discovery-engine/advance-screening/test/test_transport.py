"""Kafka offsets never outrun the owner's committed input or quarantine."""

from typing import Any, cast
from unittest.mock import Mock

import pytest

from advance_screening.delivery import resolve_recipients
from advance_screening.events import COMMAND_TOPIC
from advance_screening.transport import Intake


def intake() -> tuple[Intake, Mock, Mock]:
    adapter = Intake.__new__(Intake)
    queue, consumer = Mock(), Mock()
    adapter.queue, adapter.consumer = queue, consumer
    message = Mock()
    message.error.return_value = None
    message.value.return_value = b"exact input bytes"
    message.topic.return_value = COMMAND_TOPIC
    message.partition.return_value = 2
    message.offset.return_value = 17
    consumer.poll.return_value = message
    return adapter, queue, consumer


def test_commit_follows_durable_acceptance() -> None:
    adapter, queue, consumer = intake()

    def accept(*_args: Any) -> None:
        consumer.commit.assert_not_called()

    queue.accept.side_effect = accept
    assert adapter.once()
    queue.accept.assert_called_once_with(COMMAND_TOPIC, "", b"exact input bytes")
    consumer.commit.assert_called_once_with(
        message=consumer.poll.return_value, asynchronous=False
    )


@pytest.mark.parametrize("failure", ["accept", "quarantine"])
def test_failed_store_rewinds_without_offset_commit(failure: str) -> None:
    adapter, queue, consumer = intake()
    queue.accept.side_effect = (
        RuntimeError("database unavailable")
        if failure == "accept"
        else ValueError("bad input")
    )
    queue.quarantine.side_effect = RuntimeError("database unavailable")
    with pytest.raises(RuntimeError):
        adapter.once()
    consumer.seek.assert_called_once()
    consumer.commit.assert_not_called()


def test_bad_input_is_committed_only_after_quarantine() -> None:
    adapter, queue, consumer = intake()
    queue.accept.side_effect = ValueError("invalid schema")
    assert adapter.once()
    queue.quarantine.assert_called_once_with(
        COMMAND_TOPIC + ":2:17", b"exact input bytes"
    )
    consumer.commit.assert_called_once()


def test_routes_belong_to_advance_not_the_infrastructure() -> None:
    with pytest.raises(ValueError, match="UNDECLARED_DELIVERY_ROUTE"):
        resolve_recipients(
            "advance-screening", COMMAND_TOPIC, b'{"data":{"stage":"RESEARCH"}}'
        )
    assert resolve_recipients(
        "advance-screening", "discovery.connector-build-requests.v4", b"{}"
    ) == ("connector-builder",)
    assert resolve_recipients(
        "base-screening", COMMAND_TOPIC, b'{"data":{"stage":"SCREENING"}}'
    ) == ("advance-screening",)


def test_generic_journal_accepts_an_owner_supplied_route() -> None:
    from aelev_delivery.journal import DeliveryJournal
    from sqlalchemy import Engine

    resolver = Mock(return_value=())
    journal = DeliveryJournal(
        cast(Engine, Mock()), "owner", resolve_recipients=resolver
    )
    journal.append_in(Mock(), "owner.topic", "key", b"{}")
    resolver.assert_called_once_with("owner", "owner.topic", b"{}")
