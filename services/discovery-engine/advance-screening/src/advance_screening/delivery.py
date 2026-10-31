"""Owner-local routing policy for the generic durable-delivery artifact."""

from aelev_delivery.journal import recipients

from .handoff import BUILD_TOPIC, PUBLICATION_TOPICS


def resolve_recipients(owner: str, topic: str, raw: bytes) -> tuple[str, ...]:
    if owner == "advance-screening":
        if topic in PUBLICATION_TOPICS:
            return ()  # Kafka publication has no addressed recipient or ACK debt.
        if topic in {BUILD_TOPIC, "discovery.connector-build-request-revocations.v1"}:
            return ("connector-builder",)
    return recipients(owner, topic, raw)
