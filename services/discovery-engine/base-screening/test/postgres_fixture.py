"""Disposable PostgreSQL fixtures shared by storage integration tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from aelev_delivery.schema import create_count_tables
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

from base_screening.object_counts import install_object_count_triggers
from base_screening.processing_progress import install_processing_completion_trigger
from base_screening.schema import metadata
from base_screening.technical_recheck_projection import install_schedule_trigger
from base_screening.transfer_statistics import install_request_header_trigger


def isolated_database() -> Generator[Connection]:
    """Create a disposable database only under the explicit local test DSN."""
    url = os.getenv("AELEV_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("isolated PostgreSQL is required")
    parsed = make_url(url)
    if (
        parsed.database != "base_screening_performance_test"
        or parsed.host != "127.0.0.1"
    ):
        pytest.skip("refusing non-isolated PostgreSQL")
    name = "base_screening_test_" + uuid.uuid4().hex
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(parsed.set(database=name))
    try:
        metadata.create_all(engine)
        with engine.connect() as connection:
            create_count_tables(connection)
            install_schedule_trigger(connection)
            install_object_count_triggers(connection)
            install_processing_completion_trigger(connection)
            install_request_header_trigger(connection)
            connection.execute(
                text("""
                    INSERT INTO process_control(role, desired_state)
                    VALUES
                        ('durable-delivery', 'RUNNING'),
                        ('snapshot-recovery', 'RUNNING'),
                        ('triage', 'PAUSED'),
                        ('outbox', 'RUNNING'),
                        ('delta-consumer', 'RUNNING')
                """)
            )
            connection.execute(
                metadata.tables["exploration_policy"]
                .insert()
                .values(
                    policy_id="test",
                    version=1,
                    state="ACTIVE",
                    definition={},
                    definition_digest="sha256:" + "0" * 64,
                    created_by="test",
                )
            )
            connection.commit()
            yield connection
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()
