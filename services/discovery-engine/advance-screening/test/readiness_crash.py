"""Exit at real durable boundaries; only the isolated readiness broker is allowed."""

from __future__ import annotations

import os
import sys
from typing import Any, cast

from aelev_delivery.journal import DeliveryJournal
from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient

from advance_screening.delivery import resolve_recipients
from advance_screening.queue import Queue
from advance_screening.repository import Repository
from advance_screening.transport import Intake, Outbox

CLUSTER = "QVNDUmVhZHlUZXN0MDAwMQ"


def main() -> None:
    configuration = {"bootstrap.servers": os.environ["AELEV_ASC_TEST_KAFKA_BOOTSTRAP"]}
    assert AdminClient(configuration).list_topics(timeout=15).cluster_id == CLUSTER
    repository = Repository(os.environ["AELEV_ASC_TEST_DATABASE_URL"], mode="SERVICE")
    if sys.argv[1] == "input":

        class CrashAfterCommit(Queue):
            def accept(self, topic: str, key: str, raw: bytes) -> None:
                super().accept(topic, key, raw)
                os._exit(71)  # A real process crash, before Kafka offset commit.

        intake = Intake(
            CrashAfterCommit(repository.engine),
            {
                **configuration,
                "session.timeout.ms": 6000,
            },
            group_id=os.environ["AELEV_ASC_TEST_KAFKA_GROUP"],
        )
        for _ in range(200):
            intake.once()
        raise RuntimeError("READINESS_INPUT_CRASH_NOT_REACHED")

    class CrashAfterAck:
        def __init__(self) -> None:
            self.real = Producer({**configuration, "enable.idempotence": True})

        def produce(self, topic: str, **kwargs: Any) -> None:
            self.real.produce(topic, **kwargs)

        def flush(self, timeout: float) -> int:
            pending = self.real.flush(timeout)
            assert pending == 0
            os._exit(72)  # Broker has the bytes; the open SQL transaction aborts.

    journal = DeliveryJournal(
        repository.engine, repository.owner, resolve_recipients=resolve_recipients
    )
    publisher = Outbox(journal, configuration)
    publisher.producer = cast(Producer, CrashAfterAck())
    publisher.once()
    raise RuntimeError("READINESS_OUTPUT_CRASH_NOT_REACHED")


if __name__ == "__main__":
    main()
