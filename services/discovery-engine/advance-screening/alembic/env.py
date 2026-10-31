"""This owner's Alembic environment; no implicit worker schema creation."""

from advance_screening.schema import queue_metadata
from alembic import context

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=queue_metadata())
with context.begin_transaction():
    context.run_migrations()
