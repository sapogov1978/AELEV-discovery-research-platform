"""Immutable owner-local thematic projections of authenticated PMS publications."""

from __future__ import annotations

import json
from typing import Any, cast

from sqlalchemy import Engine, text

from .contracts import MAX_EVENT_BYTES, SHA256, digest, encode

POLICY_TOPICS = ("policy.published.v3", "policy.published.v4")
POLICY_SOURCE = "urn:aelev:policy-management"
SUBJECT_FIELDS = frozenset(
    {"title", "description", "source_language", "positive_terms", "negative_terms"}
)
SNAPSHOT_FIELDS = SUBJECT_FIELDS | {"policy_ref", "publication_id", "snapshot_digest"}


class PolicyContextError(ValueError):
    """A missing or conflicting thematic context must not enable inference."""


def _string(value: object, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
    return value


def _terms(value: object, *, minimum: int) -> list[str]:
    if not isinstance(value, list):
        raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
    values = cast(list[object], value)
    if not minimum <= len(values) <= 499:
        raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
    items = [_string(item, 12000) for item in values]
    if len(set(items)) != len(items) or any(item != item.strip() for item in items):
        raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
    return items


def _subject(value: dict[str, Any]) -> dict[str, object]:
    positive = _terms(value.get("positive_terms"), minimum=1)
    negative = _terms(value.get("negative_terms"), minimum=0)
    if (
        value.get("source_language") != "en"
        or set(positive).intersection(negative)
        or 2 + len(positive) + len(negative) > 1000
    ):
        raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
    return {
        "title": _string(value.get("title"), 300),
        "description": _string(value.get("description"), 4000),
        "source_language": "en",
        "positive_terms": positive,
        "negative_terms": negative,
    }


def validate_subject_snapshot(value: object) -> dict[str, object]:
    """Validate the exact, action-free snapshot supplied to the opaque provider."""
    if not isinstance(value, dict):
        raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
    loaded = cast(dict[str, Any], value)
    if set(loaded) != set(SNAPSHOT_FIELDS):
        raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
    policy_ref = _string(loaded.get("policy_ref"), 71)
    if not SHA256.fullmatch(policy_ref):
        raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
    snapshot = {
        "policy_ref": policy_ref,
        "publication_id": _string(loaded.get("publication_id"), 240),
        **_subject(loaded),
    }
    expected = digest(encode(snapshot))
    if loaded.get("snapshot_digest") != expected:
        raise PolicyContextError("DSS_POLICY_CONTEXT_DIGEST_MISMATCH")
    return {**snapshot, "snapshot_digest": expected}


def parse_publication(raw: bytes, topic: str) -> dict[str, Any]:
    """Verify PMS identity including actions, but project only thematic fields."""
    if topic not in POLICY_TOPICS or not raw or len(raw) > MAX_EVENT_BYTES:
        raise PolicyContextError("DSS_POLICY_PUBLICATION_INVALID")
    try:
        value: object = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PolicyContextError("DSS_POLICY_PUBLICATION_INVALID") from error
    if not isinstance(value, dict):
        raise PolicyContextError("DSS_POLICY_PUBLICATION_INVALID")
    event = cast(dict[str, Any], value)
    major = int(topic[-1])
    if (
        event.get("specversion") != "1.0"
        or event.get("source") != POLICY_SOURCE
        or event.get("type") != f"com.aelev.policy-published.v{major}"
        or not isinstance(event.get("data"), dict)
    ):
        raise PolicyContextError("DSS_POLICY_PUBLICATION_INVALID")
    data = cast(dict[str, Any], event["data"])
    subject = _subject(data)
    declaration = dict(subject)
    if major == 4:
        actions = _terms(data.get("target_actions"), minimum=1)
        if (
            2
            + len(actions)
            + len(cast(list[str], subject["positive_terms"]))
            + len(cast(list[str], subject["negative_terms"]))
            > 1000
        ):
            raise PolicyContextError("DSS_POLICY_CONTEXT_INVALID")
        declaration["target_actions"] = actions
    elif "target_actions" in data:
        raise PolicyContextError("DSS_POLICY_PUBLICATION_INVALID")
    policy_ref = digest(encode(declaration))
    if (
        data.get("policy_ref") != policy_ref
        or event.get("subject") != "policy/" + policy_ref
    ):
        raise PolicyContextError("DSS_POLICY_PUBLICATION_DIGEST_MISMATCH")
    snapshot = {
        "policy_ref": policy_ref,
        "publication_id": _string(data.get("publication_id"), 240),
        **subject,
    }
    snapshot["snapshot_digest"] = digest(encode(snapshot))
    return {
        "event_id": _string(event.get("id"), 240),
        "payload_digest": digest(raw),
        "policy_ref": policy_ref,
        "subject": subject,
        "snapshot": snapshot,
    }


class PolicyProjection:
    """No schema creation, foreign storage, HTTP lookup or active-policy fallback."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def ingest(
        self, raw: bytes, *, topic: str, partition: int = 0, offset: int = 0
    ) -> bool:
        publication = parse_publication(raw, topic)
        if (
            type(partition) is not int
            or partition < 0
            or type(offset) is not int
            or offset < 0
        ):
            raise PolicyContextError("DSS_POLICY_PUBLICATION_POSITION_INVALID")
        conflict = False
        inserted = False
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "deep-policy-event:" + publication["event_id"]},
            )
            previous = (
                connection.execute(
                    text(
                        "SELECT payload_digest,policy_ref "
                        "FROM deep_policy_projection_inbox WHERE event_id=:event"
                    ),
                    {"event": publication["event_id"]},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["payload_digest"] == publication["payload_digest"]:
                    return False
                for policy_ref in {previous["policy_ref"], publication["policy_ref"]}:
                    connection.execute(
                        text("""INSERT INTO deep_policy_context_conflict(
                            policy_ref,event_id,payload_digest)
                            VALUES(:policy,:event,:digest) ON CONFLICT DO NOTHING"""),
                        {
                            "policy": policy_ref,
                            "event": publication["event_id"],
                            "digest": publication["payload_digest"],
                        },
                    )
                conflict = True
            else:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {"key": "deep-policy-ref:" + publication["policy_ref"]},
                )
                current = connection.execute(
                    text(
                        "SELECT subject_definition FROM deep_policy_context "
                        "WHERE policy_ref=:policy"
                    ),
                    {"policy": publication["policy_ref"]},
                ).scalar_one_or_none()
                if current is not None and current != publication["subject"]:
                    connection.execute(
                        text("""INSERT INTO deep_policy_context_conflict(
                            policy_ref,event_id,payload_digest)
                            VALUES(:policy,:event,:digest) ON CONFLICT DO NOTHING"""),
                        {
                            "policy": publication["policy_ref"],
                            "event": publication["event_id"],
                            "digest": publication["payload_digest"],
                        },
                    )
                    conflict = True
                else:
                    if current is None:
                        connection.execute(
                            text("""INSERT INTO deep_policy_context(
                                policy_ref,publication_id,snapshot_digest,
                                subject_definition,snapshot)
                                VALUES(:policy,:publication,:digest,
                                    CAST(:subject AS jsonb),
                                    CAST(:snapshot AS jsonb))"""),
                            {
                                "policy": publication["policy_ref"],
                                "publication": publication["snapshot"][
                                    "publication_id"
                                ],
                                "digest": publication["snapshot"]["snapshot_digest"],
                                "subject": encode(publication["subject"]).decode(),
                                "snapshot": encode(publication["snapshot"]).decode(),
                            },
                        )
                    connection.execute(
                        text("""INSERT INTO deep_policy_projection_inbox(
                            event_id,policy_ref,payload_digest,payload,topic,
                            kafka_partition,kafka_offset)
                            VALUES(:event,:policy,:digest,:payload,:topic,:partition,:offset)"""),
                        {
                            "event": publication["event_id"],
                            "policy": publication["policy_ref"],
                            "digest": publication["payload_digest"],
                            "payload": raw,
                            "topic": topic,
                            "partition": partition,
                            "offset": offset,
                        },
                    )
                    inserted = True
        if conflict:
            raise PolicyContextError("DSS_POLICY_CONTEXT_CONFLICT")
        return inserted

    def resolve(self, policy_ref: object) -> dict[str, object]:
        if not isinstance(policy_ref, str) or not SHA256.fullmatch(policy_ref):
            raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
        with self.engine.connect() as connection:
            conflict = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_policy_context_conflict "
                    "WHERE policy_ref=:policy)"
                ),
                {"policy": policy_ref},
            ).scalar_one()
            snapshot = connection.execute(
                text(
                    "SELECT snapshot FROM deep_policy_context WHERE policy_ref=:policy"
                ),
                {"policy": policy_ref},
            ).scalar_one_or_none()
        if conflict:
            raise PolicyContextError("DSS_POLICY_CONTEXT_CONFLICT")
        if snapshot is None:
            raise PolicyContextError("DSS_MISSING_POLICY_CONTEXT")
        return validate_subject_snapshot(snapshot)
