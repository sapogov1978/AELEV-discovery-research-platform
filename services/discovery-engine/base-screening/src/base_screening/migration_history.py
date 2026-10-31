"""Execute release-owned historical SQL, never current application metadata."""

from pathlib import Path

from sqlalchemy import Connection


def apply_snapshot(connection: Connection, name: str) -> None:
    """Apply immutable SQL inside Alembic's current transaction."""
    path = Path(__file__).resolve().parents[2] / "alembic" / "snapshots" / name
    connection.exec_driver_sql(
        path.read_text(encoding="utf-8"), execution_options={"no_parameters": True}
    )
