"""Explicit owner routes for the shared durable-outbox importer."""

from aelev_delivery.journal import DeliveryJournal
from aelev_delivery.journal import recipients as discovery_recipients
from sqlalchemy import Engine

from base_screening.policy_projection import (
    LOCALIZATION_REQUEST_TOPIC,
    LOCALIZATION_REQUEST_TOPIC_V4,
    parse_event,
)

OWNER = "base-screening"
LOCALIZATION_TOPICS = {
    LOCALIZATION_REQUEST_TOPIC: 3,
    LOCALIZATION_REQUEST_TOPIC_V4: 4,
}


def recipients(owner: str, topic: str, raw: bytes) -> tuple[str, ...]:
    """Keep declared policy requests on their ordinary Kafka outbox route."""
    major = LOCALIZATION_TOPICS.get(topic)
    if owner != OWNER or major is None:
        return discovery_recipients(owner, topic, raw)
    event = parse_event(
        raw,
        f"PolicyLocalizationRequestedV{major}",
        f"com.aelev.policy-localization-requested.v{major}",
    )
    data = event["data"]
    if (
        event["source"] != "urn:aelev:base-screening"
        or data["requested_by"] != "service:base-screening"
        or data["request_id"] != event["id"]
        or data["provenance"]["producer_id"] != OWNER
    ):
        raise ValueError("BASE_LOCALIZATION_REQUEST_OWNER_INVALID")
    return ()


def create_journal(engine: Engine) -> DeliveryJournal:
    return DeliveryJournal(engine, OWNER, resolve_recipients=recipients)
