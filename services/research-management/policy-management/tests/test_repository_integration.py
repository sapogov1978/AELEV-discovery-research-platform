from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import text

from policy_management.contracts import event
from policy_management.domain import PolicyDraft, sha256
from policy_management.migration import import_legacy_policy
from policy_management.repository import ConflictError, Repository
from policy_management.restore import verify_restored_state

DATABASE_URL = os.environ.get("AELEV_PMS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="AELEV_PMS_TEST_DATABASE_URL is required for PostgreSQL integration",
)


def test_pending_localization_age_tracks_current_attempt_not_record_updates() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    assert repository.metrics()["LOCALIZATION_PENDING_AGE_SECONDS"] == 0
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Pending age regression",
                    "description": "Measure the current attempt only",
                    "source_language": "en",
                    "positive_terms": ["climate observatory"],
                    "negative_terms": ["casino"],
                    "target_actions": ["read a climate observatory report"],
                },
            }
        ),
        actor="integration-test",
    )
    repository.activate(cast(int, draft["version"]), actor="integration-test")
    request_id = str(uuid.uuid4())
    repository.request_localization(
        request_id=request_id,
        request_digest=sha256(request_id.encode()),
        target_language="ru",
        requested_by="integration-test",
        causation_id=request_id,
    )
    with repository.engine.begin() as connection:
        connection.execute(
            text("""
                UPDATE outbox_event o SET created_at=now()-interval '10 minutes'
                FROM policy_translation_line t WHERE o.event_id=t.request_id
            """)
        )
        connection.execute(
            text("""
                UPDATE policy_localization
                SET created_at=now()-interval '2 days',updated_at=now()
            """)
        )
        connection.execute(
            text("UPDATE policy_translation_line SET state='READY' WHERE line_index=0")
        )
    assert 599 <= repository.metrics()["LOCALIZATION_PENDING_AGE_SECONDS"] < 610

    repository.retry_localization(
        target_language="ru",
        actor="integration-test",
        causation_id=str(uuid.uuid4()),
    )
    assert 0 <= repository.metrics()["LOCALIZATION_PENDING_AGE_SECONDS"] < 10
    with repository.engine.begin() as connection:
        connection.execute(
            text("""
                UPDATE outbox_event o SET created_at=now()-interval '2 minutes'
                FROM policy_translation_line t
                WHERE o.event_id=t.request_id AND t.attempt=2
            """)
        )
        connection.execute(
            text("UPDATE policy_localization SET updated_at=now()-interval '1 day'")
        )
    assert 119 <= repository.metrics()["LOCALIZATION_PENDING_AGE_SECONDS"] < 130

    for state in ("READY", "FAILED"):
        with repository.engine.begin() as connection:
            connection.execute(
                text("UPDATE policy_localization SET state=:state"), {"state": state}
            )
        assert repository.metrics()["LOCALIZATION_PENDING_AGE_SECONDS"] == 0


def test_outbox_wait_excludes_acknowledged_events() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    assert repository.metrics()["OUTBOX_OLDEST_AGE_SECONDS"] == 0
    with repository.engine.begin() as connection:
        for event_id, state, age in (
            ("waiting-oldest", "PENDING", 300),
            ("waiting-newer", "PENDING", 120),
            ("already-sent", "PUBLISHED", 86400),
        ):
            connection.execute(
                text("""
                    INSERT INTO outbox_event(
                        event_id,event_type,topic,partition_key,payload_digest,
                        payload,state,created_at,published_at
                    ) VALUES(
                        :id,'TranslationRequestedV2','translation.requests.priority.v2',
                        :id,:digest,:payload,:state,now()-make_interval(secs => :age),
                        CASE WHEN :is_published THEN now() ELSE NULL END
                    )
                """),
                {
                    "id": event_id,
                    "state": state,
                    "is_published": state == "PUBLISHED",
                    "age": age,
                    "payload": b"{}",
                    "digest": sha256(b"{}"),
                },
            )
    assert 299 <= repository.metrics()["OUTBOX_OLDEST_AGE_SECONDS"] < 310
    repository.mark_published("waiting-oldest", sha256(b"{}"))
    assert 119 <= repository.metrics()["OUTBOX_OLDEST_AGE_SECONDS"] < 130
    repository.mark_published("waiting-newer", sha256(b"{}"))
    assert repository.metrics()["OUTBOX_OLDEST_AGE_SECONDS"] == 0


@pytest.mark.parametrize(
    "durations",
    [
        None,
        [1000, 2000, 3000, 4000, 5000],
        [1000, None, 3000, 4000, 5000],
        [0, 0, 0, 0, 0],
    ],
)
def test_policy_activation_and_line_localization_are_transactional(
    durations: list[int | None] | None,
) -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    draft = PolicyDraft.model_validate(
        {
            "definition": {
                "title": "Integration policy",
                "description": "Transaction path",
                "source_language": "en",
                "positive_terms": ["research institute"],
                "negative_terms": ["climate observatory"],
                "target_actions": ["read a research report"],
            },
        }
    )
    created = repository.create_policy(draft, actor="test-admin")
    activated = repository.activate(cast(int, created["version"]), actor="test-admin")
    assert activated["state"] == "ACTIVE"

    request_id = str(uuid.uuid4())
    pending = repository.request_localization(
        request_id=request_id,
        request_digest=sha256(request_id.encode()),
        target_language="ru",
        requested_by="integration-test",
        causation_id=request_id,
    )
    assert pending["state"] == "PENDING"

    translation_requests: list[tuple[dict[str, object], dict[str, Any]]] = []
    for row in repository.pending_outbox():
        payload = cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))
        if (
            payload["type"] == "com.aelev.translation-requested.v2"
            and payload["causationid"] == request_id
        ):
            translation_requests.append((row, payload))
    assert len(translation_requests) == 5
    assert all(
        "translator_ref" not in request["data"] for _, request in translation_requests
    )
    assert all(
        "operation" not in request["data"] for _, request in translation_requests
    )

    base_offset = uuid.uuid4().int % 1_000_000_000
    for offset, (row, request) in enumerate(translation_requests):
        data = cast(dict[str, Any], request["data"])
        raw, _ = event(
            "TranslationCompletedV2",
            event_id=str(uuid.uuid4()),
            subject="translation/" + data["request_id"],
            correlation_id=request["correlationid"],
            causation_id=data["request_id"],
            producer="translator-service",
            owner_context="TRANSLATOR_SERVICE",
            data={
                "recorded_at": datetime.now(UTC).isoformat(),
                "request_id": data["request_id"],
                "request_digest": row["payload_digest"],
                "source_language": "en",
                "target_language": "ru",
                "source_digest": data["source_digest"],
                "status": "SUCCEEDED",
                "translated_text": "перевод: " + str(data["text"]),
                "warnings": [],
                "error_code": "",
                **(
                    {"execution_duration_ms": durations[offset]}
                    if durations is not None and durations[offset] is not None
                    else {}
                ),
            },
        )
        repository.accept_translation_result(
            raw,
            topic="translation.results.v2",
            partition=0,
            offset=base_offset + offset,
        )
        repository.accept_translation_result(
            raw,
            topic="translation.results.v2",
            partition=0,
            offset=base_offset + offset,
        )

    localizations = repository.localizations()
    assert len(localizations) == 1
    assert localizations[0]["state"] == "READY"
    assert localizations[0]["completed_lines"] == 5
    with repository.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE policy_localization "
                "SET created_at=now()-interval '2 days',updated_at=now()"
            )
        )
    metrics = repository.metrics()
    fully_measured = durations is not None and all(
        value is not None for value in durations
    )
    assert metrics["TRANSLATION_EXECUTION_COUNT"] == int(fully_measured)
    expected_seconds = (
        sum(value or 0 for value in (durations or [])) / 1000 if fully_measured else 0
    )
    assert metrics["TRANSLATION_EXECUTION_SUM_SECONDS"] == expected_seconds
    assert metrics["TRANSLATION_EXECUTION_MAX_SECONDS"] == expected_seconds
    results: list[dict[str, Any]] = [
        cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))
        for row in repository.pending_outbox()
        if row["topic"] == "policy.localization-results.v4"
        and cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))[
            "correlationid"
        ]
        == request_id
    ]
    assert len(results) == 1
    assert results[0]["data"]["request_id"] == request_id
    assert results[0]["data"]["title"] == "перевод: Integration policy"
    assert results[0]["data"]["positive_terms"] == ["перевод: research institute"]
    assert results[0]["data"]["negative_terms"] == ["перевод: climate observatory"]
    assert results[0]["data"]["target_actions"] == ["перевод: read a research report"]


def test_policy_crud_preserves_replaced_and_withdrawn_versions() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    original = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Original draft",
                    "description": "Original description",
                    "source_language": "en",
                    "positive_terms": ["first positive"],
                    "negative_terms": ["first negative"],
                    "target_actions": ["first action"],
                },
            }
        ),
        actor="test-admin",
    )
    replacement_definition = PolicyDraft.model_validate(
        {
            "definition": {
                "title": "Replacement draft",
                "description": "Replacement description",
                "source_language": "en",
                "positive_terms": ["second positive"],
                "negative_terms": ["second negative"],
                "target_actions": ["second action"],
            },
        }
    ).definition
    replacement = repository.replace_policy(
        cast(int, original["version"]), replacement_definition, actor="test-admin"
    )
    replay = repository.replace_policy(
        cast(int, original["version"]), replacement_definition, actor="test-admin"
    )
    assert replay["policy_id"] == replacement["policy_id"]
    assert repository.policy(cast(int, original["version"]))["state"] == "SUPERSEDED"
    assert (
        repository.policy(cast(int, original["version"]))["superseded_by"]
        == (replacement["policy_id"])
    )

    withdrawn = repository.withdraw_policy(
        cast(int, replacement["version"]), actor="test-admin"
    )
    assert withdrawn["state"] == "WITHDRAWN"
    assert (
        repository.withdraw_policy(
            cast(int, replacement["version"]), actor="test-admin"
        )["state"]
        == "WITHDRAWN"
    )
    assert len(repository.policies()) >= 2
    with pytest.raises(ConflictError, match="POLICY_VERSION_NOT_ACTIVATABLE"):
        repository.activate(cast(int, replacement["version"]), actor="test-admin")


def test_legacy_import_is_idempotent_and_restore_verifiable(tmp_path: Path) -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    content = {
        "name": "Migrated policy",
        "description": "Offline transfer",
        "subject_profile": {
            "source_language": "en",
            "subject_area": "Migrated policy",
            "positive_terms": ["climate observatory"],
            "excluded_terms": ["casino"],
            "excluded_topics": [],
        },
    }
    artifact = {
        "schema_version": "1.0.0",
        "title": "Migrated policy",
        "description": "Offline transfer",
        "source_language": "en",
        "content_schema": "urn:aelev:policy:line-document:v1",
        "content": content,
        "content_digest": sha256(
            json.dumps(
                content,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ),
        "line_paths": [
            "/subject_profile/subject_area",
            "/description",
            "/subject_profile/positive_terms/0",
            "/subject_profile/excluded_terms/0",
        ],
        "lines": [
            "Migrated policy",
            "Offline transfer",
            "climate observatory",
            "casino",
        ],
        "localizations": [
            {
                "target_language": "de",
                "lines": [
                    "Migrierte Richtlinie",
                    "Offline-Transfer",
                    "Klimaobservatorium",
                    "Kasino",
                ],
            }
        ],
        "source_ref": "legacy-policy:7",
    }
    source = tmp_path / "policy.json"
    source.write_text(json.dumps(artifact), encoding="utf-8")

    first = import_legacy_policy(
        repository, source, actor="migration:test", activate=True
    )
    second = import_legacy_policy(
        repository, source, actor="migration:test", activate=True
    )

    assert first["policy_ref"] == second["policy_ref"]
    assert second["state"] == "ACTIVE"
    assert second["localization_count"] == 1
    counts = verify_restored_state(repository)
    assert counts["policies"] >= 1
    assert counts["localizations"] >= 1


def test_activation_rolls_back_when_publication_exceeds_topic_limit() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL, max_event_bytes=1024)
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Oversized publication",
                    "description": "Large declaration",
                    "source_language": "en",
                    "positive_terms": ["x" * 900],
                    "negative_terms": ["casino"],
                    "target_actions": ["read an API"],
                },
            }
        ),
        actor="integration-test",
    )
    with pytest.raises(ConflictError, match="PMS_EVENT_TOO_LARGE"):
        repository.activate(cast(int, draft["version"]), actor="integration-test")
    record = next(
        item
        for item in repository.policies()
        if item["policy_id"] == draft["policy_id"]
    )
    assert record["state"] == "DRAFT"


def test_maximum_line_count_creates_one_bounded_priority_request_per_line() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Maximum line count",
                    "description": "Maximum translated declaration",
                    "source_language": "en",
                    "positive_terms": [
                        f"positive policy term {index}" for index in range(499)
                    ],
                    "negative_terms": [
                        f"negative policy term {index}" for index in range(498)
                    ],
                    "target_actions": ["read an API"],
                },
            }
        ),
        actor="integration-test",
    )
    repository.activate(cast(int, draft["version"]), actor="integration-test")
    request_id = str(uuid.uuid4())
    repository.request_localization(
        request_id=request_id,
        request_digest=sha256(request_id.encode()),
        target_language="de",
        requested_by="integration-test",
        causation_id=request_id,
    )
    requests = [
        cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))
        for row in repository.pending_outbox(limit=1100)
        if row["topic"] == "translation.requests.priority.v2"
        and cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))["causationid"]
        == request_id
    ]
    assert len(requests) == 1000
    assert all(
        len(json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode())
        < repository.max_event_bytes
        for request in requests
    )


def test_retry_uses_a_new_attempt_and_ignores_a_late_old_result() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Retry policy",
                    "description": "Retry every declaration string",
                    "source_language": "en",
                    "positive_terms": ["climate observatory"],
                    "negative_terms": ["casino"],
                    "target_actions": ["read a climate observatory report"],
                },
            }
        ),
        actor="integration-test",
    )
    repository.activate(cast(int, draft["version"]), actor="integration-test")
    request_id = str(uuid.uuid4())
    repository.request_localization(
        request_id=request_id,
        request_digest=sha256(request_id.encode()),
        target_language="ru",
        requested_by="integration-test",
        causation_id=request_id,
    )
    first_requests = [
        (row, cast(dict[str, Any], json.loads(cast(bytes, row["payload"]))))
        for row in repository.pending_outbox()
        if row["topic"] == "translation.requests.priority.v2"
    ]
    first_row, first_request = first_requests[0]
    assert len(first_requests) == 5
    first_ids = {
        cast(dict[str, Any], request["data"])["request_id"]
        for _, request in first_requests
    }
    repository.retry_localization(
        target_language="ru",
        actor="integration-test",
        causation_id=str(uuid.uuid4()),
    )
    requests = [
        (row, cast(dict[str, Any], json.loads(cast(bytes, row["payload"]))))
        for row in repository.pending_outbox()
        if row["topic"] == "translation.requests.priority.v2"
    ]
    second_requests = [
        item
        for item in requests
        if cast(dict[str, Any], item[1]["data"])["request_id"] not in first_ids
    ]
    assert len(second_requests) == len(first_requests)

    def result(
        row: dict[str, object],
        request: dict[str, Any],
        translated: str,
        execution_ms: int = 10,
    ) -> bytes:
        data = cast(dict[str, Any], request["data"])
        raw, _ = event(
            "TranslationCompletedV2",
            event_id=str(uuid.uuid4()),
            subject="translation/" + str(data["request_id"]),
            correlation_id=str(request["correlationid"]),
            causation_id=str(data["request_id"]),
            producer="translator-service",
            owner_context="TRANSLATOR_SERVICE",
            data={
                "recorded_at": datetime.now(UTC).isoformat(),
                "request_id": data["request_id"],
                "request_digest": row["payload_digest"],
                "source_language": "en",
                "target_language": "ru",
                "source_digest": data["source_digest"],
                "status": "SUCCEEDED",
                "translated_text": translated,
                "execution_duration_ms": execution_ms,
                "warnings": [],
                "error_code": "",
            },
        )
        return raw

    repository.accept_translation_result(
        result(first_row, first_request, "старый результат", execution_ms=999999),
        topic="translation.results.v2",
        partition=0,
        offset=uuid.uuid4().int % 1_000_000_000,
    )
    pending = repository.localizations()[0]
    assert pending["current_attempt"] == 2
    assert pending["state"] == "PENDING"
    assert pending["completed_lines"] == 0

    for index, (second_row, second_request) in enumerate(second_requests):
        repository.accept_translation_result(
            result(second_row, second_request, f"новый результат {index}"),
            topic="translation.results.v2",
            partition=0,
            offset=uuid.uuid4().int % 1_000_000_000,
        )
    ready = repository.localizations()[0]
    assert ready["current_attempt"] == 2
    assert ready["state"] == "READY"
    assert ready["completed_lines"] == len(second_requests)
    assert repository.metrics()["TRANSLATION_EXECUTION_COUNT"] == 1
    assert repository.metrics()["TRANSLATION_EXECUTION_SUM_SECONDS"] == 0.05


def test_scheduler_rechecks_unsupported_language_after_waiting_period() -> None:
    assert DATABASE_URL is not None
    repository = Repository(DATABASE_URL)
    draft = repository.create_policy(
        PolicyDraft.model_validate(
            {
                "definition": {
                    "title": "Unsupported language",
                    "description": "Unsupported translation target",
                    "source_language": "en",
                    "positive_terms": ["climate observatory"],
                    "negative_terms": ["casino"],
                    "target_actions": ["read a climate observatory report"],
                },
            }
        ),
        actor="integration-test",
    )
    repository.activate(cast(int, draft["version"]), actor="integration-test")
    request_id = str(uuid.uuid4())
    repository.request_localization(
        request_id=request_id,
        request_digest=sha256(request_id.encode()),
        target_language="zz",
        requested_by="integration-test",
        causation_id=request_id,
    )
    row = next(
        row
        for row in repository.pending_outbox()
        if row["topic"] == "translation.requests.priority.v2"
    )
    request = cast(dict[str, Any], json.loads(cast(bytes, row["payload"])))
    data = cast(dict[str, Any], request["data"])
    failed, _ = event(
        "TranslationCompletedV2",
        event_id=str(uuid.uuid4()),
        subject="translation/" + str(data["request_id"]),
        correlation_id=str(request["correlationid"]),
        causation_id=str(data["request_id"]),
        producer="translator-service",
        owner_context="TRANSLATOR_SERVICE",
        data={
            "recorded_at": datetime.now(UTC).isoformat(),
            "request_id": data["request_id"],
            "request_digest": row["payload_digest"],
            "source_language": "en",
            "target_language": "zz",
            "source_digest": data["source_digest"],
            "status": "FAILED",
            "translated_text": "",
            "warnings": [],
            "error_code": "TRANSLATOR_UNSUPPORTED_TARGET_LANGUAGE",
        },
    )
    repository.accept_translation_result(
        failed,
        topic="translation.results.v2",
        partition=0,
        offset=uuid.uuid4().int % 1_000_000_000,
    )
    failed_localization = repository.localizations()[0]
    assert failed_localization["state"] == "FAILED"
    assert failed_localization["uses_english_fallback"] is True
    assert repository.retry_outdated_unsupported_localizations() == 0

    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE policy_localization SET updated_at=now()-interval '2 days'")
        )
    upgraded = Repository(DATABASE_URL)
    assert upgraded.retry_outdated_unsupported_localizations() == 1
    pending = upgraded.localizations()[0]
    assert pending["state"] == "PENDING"
    assert pending["current_attempt"] == 2
    assert "requested_translator_ref" not in pending
    assert upgraded.retry_outdated_unsupported_localizations() == 0
