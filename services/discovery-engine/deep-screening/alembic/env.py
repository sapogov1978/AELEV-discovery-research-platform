"""Alembic environment for the independently owned Deep Screening database."""

from __future__ import annotations

from logging.config import fileConfig
from typing import cast

from sqlalchemy import Connection, engine_from_config, pool

from alembic import context
from deep_screening.storage import database_url

configuration = context.config
if configuration.config_file_name is not None:
    fileConfig(configuration.config_file_name)
if configuration.attributes.get("connection") is None:
    configuration.set_main_option("sqlalchemy.url", database_url().replace("%", "%%"))


def run_migrations_offline() -> None:
    context.configure(
        url=configuration.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied = cast(Connection | None, configuration.attributes.get("connection"))
    if supplied is not None:
        context.configure(connection=supplied)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = engine_from_config(
        configuration.get_section(configuration.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
