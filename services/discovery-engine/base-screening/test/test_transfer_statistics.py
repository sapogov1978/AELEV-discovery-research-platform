"""Projected headers preserve exact counts for current requests and Kafka ACKs."""

import json
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from postgres_fixture import isolated_database
from sqlalchemy import Connection, text

from base_screening.transfer_statistics import rebuild_request_headers, transfer_counts


@pytest.fixture
def database() -> Generator[Connection]:
    yield from isolated_database()


def _dispatch(connection: Connection, job: str, frontier: str, state: str) -> None:
    connection.execute(
        text("""
            INSERT INTO frontier_item(frontier_id,domain_name,url,state)
            VALUES(:id,:domain,:url,'DISCOVERED') ON CONFLICT DO NOTHING
        """),
        {
            "id": frontier,
            "domain": frontier + ".invalid",
            "url": f"https://{frontier}.invalid/",
        },
    )
    connection.execute(
        text("""
            INSERT INTO frontier_feature_set(feature_set_id,frontier_id,
                extractor_version,content_digest,resolved_url,features,observed_at)
            VALUES(:job,:id,:job,'sha256:test',:url,'{}',now())
        """),
        {"job": job, "id": frontier, "url": f"https://{frontier}.invalid/"},
    )
    connection.execute(
        text("""
            INSERT INTO frontier_policy_decision(decision_id,feature_set_id,
                policy_id,version,state,reason_codes)
            VALUES(:job,:job,'test',1,'RECHECK',ARRAY[]::text[])
        """),
        {"job": job},
    )
    connection.execute(
        text("""
            INSERT INTO cascade_dispatch(job_id,frontier_id,decision_id,stage,
                generation,state,context)
            VALUES(:job,:id,:job,'SCREENING',1,:state,'{}')
        """),
        {"job": job, "id": frontier, "state": state},
    )


def _event(
    connection: Connection,
    event: str,
    job: str,
    frontier: str,
    *,
    state: str = "PUBLISHED",
    action: str = "REQUEST",
) -> None:
    connection.execute(
        text("""
            INSERT INTO outbox_event(event_id,event_type,topic,partition_key,
                payload_digest,payload,state)
            VALUES(:event,'com.aelev.discovery-stage-command.v1','test',:id,
                'sha256:test',:payload,:state)
        """),
        {
            "event": event,
            "id": frontier,
            "state": state,
            "payload": json.dumps(
                {
                    "data": {
                        "job_id": job,
                        "action": action,
                        "context": {"text": "synthetic material " * 1000},
                    },
                }
            ).encode(),
        },
    )


def test_counts_match_original_predicate_and_preserve_generation_scope(
    database: Connection,
) -> None:
    for job, frontier, state in (
        ("published", "published", "PENDING"),
        ("pending", "pending", "PENDING"),
        ("cancelled", "cancelled", "CANCELLED"),
        ("cancelling", "cancelling", "CANCEL_PENDING"),
        ("old", "renewed", "CANCELLED"),
        ("new", "renewed", "PENDING"),
        ("mismatch", "mismatch", "PENDING"),
    ):
        _dispatch(database, job, frontier, state)
    _event(database, "published", "published", "published")
    _event(database, "duplicate", "published", "published")
    _event(database, "pending", "pending", "pending", state="PENDING")
    _event(database, "cancel", "pending", "pending", action="CANCEL")
    _event(database, "cancelled", "cancelled", "cancelled")
    _event(database, "cancelling", "cancelling", "cancelling")
    _event(database, "old", "old", "renewed")
    _event(database, "new", "new", "renewed", state="PENDING")
    _event(database, "wrong-job", "unknown", "mismatch")
    _event(database, "wrong-key", "mismatch", "other")
    _event(database, "superseded", "mismatch", "mismatch", state="SUPERSEDED")
    assert transfer_counts(database) == (2, 1)
    for state, expected in (("PENDING", 2), ("PUBLISHED", 1)):
        original = database.execute(
            text("""
            SELECT count(DISTINCT dispatch.frontier_id)
            FROM cascade_dispatch dispatch JOIN outbox_event event
              ON event.partition_key=dispatch.frontier_id AND event.state=:state
             AND event.event_type='com.aelev.discovery-stage-command.v1'
             AND convert_from(event.payload,'UTF8')::jsonb
                   #>> '{data,job_id}'=dispatch.job_id
             AND convert_from(event.payload,'UTF8')::jsonb
                   #>> '{data,action}'='REQUEST'
            WHERE dispatch.state NOT IN ('CANCEL_PENDING','CANCELLED')
        """),
            {"state": state},
        ).scalar_one()
        assert original == expected
    before = list(
        database.execute(
            text("SELECT event_id,payload,state FROM outbox_event ORDER BY event_id")
        )
    )
    rebuild_request_headers(database)
    assert transfer_counts(database) == (2, 1)
    assert (
        list(
            database.execute(
                text(
                    "SELECT event_id,payload,state FROM outbox_event ORDER BY event_id"
                )
            )
        )
        == before
    )
    database.execute(
        text("UPDATE outbox_event SET state='PUBLISHED' WHERE event_id='pending'")
    )
    assert transfer_counts(database) == (1, 2)
    database.execute(
        text(
            "UPDATE cascade_dispatch SET state='CANCEL_PENDING' "
            "WHERE job_id='published'"
        )
    )
    assert transfer_counts(database) == (1, 1)


def test_projection_is_atomic_and_tracks_payload_but_not_other_events(
    database: Connection,
) -> None:
    with database.begin_nested() as savepoint:
        _event(database, "rolled-back", "job", "page")
        assert (
            database.execute(
                text("SELECT count(*) FROM outbox_stage_request")
            ).scalar_one()
            == 1
        )
        savepoint.rollback()
    assert (
        database.execute(text("SELECT count(*) FROM outbox_stage_request")).scalar_one()
        == 0
    )
    _event(database, "updated", "job", "page")
    database.execute(
        text("""
        UPDATE outbox_event SET payload=convert_to(
            '{"data":{"job_id":"job","action":"CANCEL"}}','UTF8')
        WHERE event_id='updated'
    """)
    )
    assert (
        database.execute(text("SELECT count(*) FROM outbox_stage_request")).scalar_one()
        == 0
    )
    database.execute(
        text("""
        INSERT INTO outbox_event(event_id,event_type,topic,partition_key,
            payload_digest,payload) VALUES('other','other','test','page',
                'sha256:test',decode('ff','hex'))
    """)
    )
    rebuild_request_headers(database)
    assert (
        database.execute(text("SELECT count(*) FROM outbox_stage_request")).scalar_one()
        == 0
    )


@pytest.mark.parametrize("previous_revision", ["20261015_0074", "20261016_0075"])
def test_migration_backfills_old_events_without_rewriting_them(
    database: Connection,
    monkeypatch: pytest.MonkeyPatch,
    previous_revision: str,
) -> None:
    database.execute(text("DROP TRIGGER aelev_stage_request_header ON outbox_event"))
    database.execute(text("DROP TABLE outbox_stage_request"))
    if previous_revision == "20261015_0074":
        database.execute(
            text("DROP TRIGGER trg_aelev_processing_completion ON frontier_item")
        )
        database.execute(
            text("ALTER TABLE frontier_item DROP COLUMN processing_completed_at")
        )
    _dispatch(database, "old", "page", "PENDING")
    _event(database, "old", "old", "page")
    database.commit()
    monkeypatch.setenv(
        "AELEV_BSS_DATABASE_URL",
        database.engine.url.render_as_string(hide_password=False),
    )
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
    )
    command.stamp(config, previous_revision)
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    assert transfer_counts(database) == (0, 1)
    _event(database, "after-upgrade", "old", "page")
    assert (
        database.execute(text("SELECT count(*) FROM outbox_stage_request")).scalar_one()
        == 2
    )
