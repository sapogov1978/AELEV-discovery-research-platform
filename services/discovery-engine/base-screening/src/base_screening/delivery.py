# pyright: reportPrivateUsage=false
"""Domain adapters for the owner's Kafka-only durable delivery worker."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from aelev_delivery.journal import SNAPSHOT_TOPIC
from aelev_delivery.runtime import DeliveryRuntime

from base_screening import health_heartbeat as health
from base_screening.delivery_routes import create_journal

if TYPE_CHECKING:
    from base_screening.repository import Repository


def run(repository: "Repository") -> None:
    from base_screening.contracts import (
        EXPECTED_TOPIC,
        KafkaCoordinate,
        parse_delta_batch,
    )
    from base_screening.repository import InputConflictError
    from base_screening.runtime import _kafka_configuration
    from base_screening.zone_snapshot import SnapshotReceiver

    snapshots = SnapshotReceiver(repository)

    def accept(topic: str, _key: str, raw: bytes) -> None:
        if topic == EXPECTED_TOPIC:
            coordinate = KafkaCoordinate(topic, -1, -1)
            try:
                repository.accept(parse_delta_batch(raw, coordinate), coordinate)
            except InputConflictError as error:
                raise ValueError("DOMAIN_INPUT_CONFLICT") from error
        elif topic == "discovery.domain-delegation-lifecycle.v1":
            from base_screening.delegation_lifecycle import accept_lifecycle

            accept_lifecycle(repository, raw)
        elif topic == SNAPSHOT_TOPIC:
            snapshots.accept(raw)
        else:
            raise ValueError("UNDECLARED_OWNER_DELIVERY_INPUT")

    runtime = DeliveryRuntime(
        create_journal(repository._engine),
        _kafka_configuration("base-screening-durable-delivery"),
        accept,
    )

    def controlled(work: Callable[[], int]) -> object:
        health.progress()
        with health.operation():
            return repository.processes.run("durable-delivery", work)

    runtime.run(controlled)
