"""Isolation for PostgreSQL-backed policy-management tests."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, inspect, text


@pytest.fixture(autouse=True)
def isolate_policy_management_database() -> Iterator[None]:
    """Give every integration test an empty owned schema without dropping DDL."""
    database_url = os.environ.get("AELEV_PMS_TEST_DATABASE_URL")
    if database_url is None:
        yield
        return
    engine = create_engine(database_url)
    try:
        tables = sorted(
            table
            for table in inspect(engine).get_table_names()
            if table != "alembic_version"
        )
        if tables:
            quoted = ", ".join(
                engine.dialect.identifier_preparer.quote(table) for table in tables
            )
            with engine.begin() as connection:
                connection.execute(
                    text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")
                )
                if "policy_control" in tables:
                    connection.execute(
                        text(
                            "INSERT INTO policy_control(singleton,activation_sequence) "
                            "VALUES(true,0)"
                        )
                    )
        yield
    finally:
        engine.dispose()
