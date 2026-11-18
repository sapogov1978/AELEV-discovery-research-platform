from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import engine_from_config, pool

from alembic import context
from zone_ingestion.schema import metadata

config = context.config
database_url_file = os.environ.get("AELEV_ZIS_DATABASE_URL_FILE", "").strip()
if os.environ.get("AELEV_ZIS_DATABASE_URL", "").strip():
    raise RuntimeError(
        "AELEV_ZIS_DATABASE_URL must not be passed directly; use "
        "AELEV_ZIS_DATABASE_URL_FILE"
    )
if not database_url_file:
    raise RuntimeError("AELEV_ZIS_DATABASE_URL_FILE is required")
database_url = Path(database_url_file).read_text(encoding="utf-8").strip()
if not database_url:
    raise RuntimeError("AELEV_ZIS_DATABASE_URL_FILE is empty")
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
