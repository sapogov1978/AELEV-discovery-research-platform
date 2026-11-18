"""Alembic environment for the Discovery Scope owner database."""

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from discovery_scope.storage import database_url

configuration = context.config
if configuration.config_file_name is not None:
    fileConfig(configuration.config_file_name)
configuration.set_main_option("sqlalchemy.url", database_url().replace("%", "%%"))


def run_migrations_online() -> None:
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
    raise RuntimeError("DSC_OFFLINE_MIGRATION_FORBIDDEN")
run_migrations_online()
