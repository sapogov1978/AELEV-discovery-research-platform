"""Represent exact research targets separately from their network origin."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261029_0002"
down_revision = "20261028_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    identity = connection.execute(
        text("SELECT owner,schema_version FROM scope_identity")
    ).one()
    if identity != ("discovery-scope", 1):
        raise RuntimeError("DSC_REFUSING_FOREIGN_DATABASE")
    statements = [
        "ALTER TABLE scope_state ADD COLUMN contract_version integer NOT NULL "
        "DEFAULT 1",
        "ALTER TABLE scope_list_entry ADD COLUMN target_id text",
        "ALTER TABLE scope_list_entry ADD COLUMN target_url text",
        "ALTER TABLE scope_list_entry ADD COLUMN origin_id text",
        "ALTER TABLE scope_list_entry ADD COLUMN origin_url text",
        "ALTER TABLE scope_list_entry ADD COLUMN target_kind text",
        "UPDATE scope_list_entry SET target_id=site_id,target_url=site_url,"
        "origin_id=site_id,origin_url=site_url,target_kind='ORIGIN'",
        "ALTER TABLE scope_list_entry ALTER COLUMN target_id SET NOT NULL",
        "ALTER TABLE scope_list_entry ALTER COLUMN target_url SET NOT NULL",
        "ALTER TABLE scope_list_entry ALTER COLUMN origin_id SET NOT NULL",
        "ALTER TABLE scope_list_entry ALTER COLUMN origin_url SET NOT NULL",
        "ALTER TABLE scope_list_entry ALTER COLUMN target_kind SET NOT NULL",
        "ALTER TABLE scope_list_entry ADD CONSTRAINT scope_target_kind_check "
        "CHECK(target_kind IN ('ORIGIN','EXACT_URL'))",
        "ALTER TABLE scope_list_entry DROP CONSTRAINT "
        "scope_list_entry_list_version_site_id_key",
        "DROP INDEX uq_scope_list_entry_active_site",
        "ALTER TABLE scope_list_entry ADD CONSTRAINT "
        "scope_list_entry_version_target_key "
        "UNIQUE(list_version,target_id)",
        "CREATE UNIQUE INDEX uq_scope_list_entry_active_target ON "
        "scope_list_entry(target_id) WHERE active",
        "ALTER TABLE scope_identity DROP CONSTRAINT "
        "scope_identity_schema_version_check",
        "UPDATE scope_identity SET schema_version=2",
        "ALTER TABLE scope_identity ADD CONSTRAINT scope_identity_schema_version_check "
        "CHECK(schema_version=2)",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSC_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
