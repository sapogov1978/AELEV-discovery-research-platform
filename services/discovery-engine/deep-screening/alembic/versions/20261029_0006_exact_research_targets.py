"""Separate exact research targets from shared network origins."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op

revision = "20261029_0006"
down_revision = "20261029_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    identity = connection.execute(
        text("SELECT owner,schema_version FROM deep_identity")
    ).one()
    if identity != ("deep-screening", 5):
        raise RuntimeError("DSS_REFUSING_FOREIGN_DATABASE")
    statements = [
        "ALTER TABLE deep_acceptance DROP CONSTRAINT "
        "deep_acceptance_admission_source_check",
        "ALTER TABLE deep_acceptance ADD CONSTRAINT "
        "deep_acceptance_admission_source_check CHECK(admission_source IN "
        "('ADVANCE_SCREENING','USER_DOMAIN_LIST','USER_RESEARCH_TARGET'))",
        "ALTER TABLE deep_acceptance ADD COLUMN target_id text",
        "ALTER TABLE deep_acceptance ADD COLUMN target_url text",
        "ALTER TABLE deep_acceptance ADD COLUMN target_kind text",
        "ALTER TABLE deep_acceptance ADD COLUMN origin_id text",
        "ALTER TABLE deep_acceptance ADD COLUMN origin_url text",
        "UPDATE deep_acceptance SET target_id=site_id,target_url=site_url,"
        "target_kind='ORIGIN',origin_id=site_id,origin_url=site_url",
        "ALTER TABLE deep_acceptance ALTER COLUMN target_id SET NOT NULL",
        "ALTER TABLE deep_acceptance ALTER COLUMN target_url SET NOT NULL",
        "ALTER TABLE deep_acceptance ALTER COLUMN target_kind SET NOT NULL",
        "ALTER TABLE deep_acceptance ALTER COLUMN origin_id SET NOT NULL",
        "ALTER TABLE deep_acceptance ALTER COLUMN origin_url SET NOT NULL",
        "ALTER TABLE deep_acceptance ADD CONSTRAINT deep_target_kind_check "
        "CHECK(target_kind IN ('ORIGIN','EXACT_URL'))",
        "CREATE INDEX ix_deep_acceptance_target ON deep_acceptance(target_id,active)",
        "ALTER TABLE deep_job ADD COLUMN target_id text",
        "UPDATE deep_job SET target_id=site_id",
        "ALTER TABLE deep_job ALTER COLUMN target_id SET NOT NULL",
        "CREATE INDEX ix_deep_job_target ON deep_job(target_id,state)",
        "ALTER TABLE deep_revocation ADD COLUMN target_id text",
        "UPDATE deep_revocation SET target_id=site_id",
        "ALTER TABLE deep_revocation ALTER COLUMN target_id SET NOT NULL",
        "ALTER TABLE deep_package ADD COLUMN target_id text",
        "UPDATE deep_package SET target_id=site_id",
        "ALTER TABLE deep_package ALTER COLUMN target_id SET NOT NULL",
        "ALTER TABLE deep_package DROP CONSTRAINT "
        "deep_package_site_id_package_version_key",
        "ALTER TABLE deep_package ADD CONSTRAINT deep_package_target_version_key "
        "UNIQUE(target_id,package_version)",
        "ALTER TABLE deep_identity DROP CONSTRAINT deep_identity_schema_version_check",
        "UPDATE deep_identity SET schema_version=6",
        "ALTER TABLE deep_identity ADD CONSTRAINT deep_identity_schema_version_check "
        "CHECK(schema_version=6)",
    ]
    for statement in statements:
        connection.execute(text(statement))


def downgrade() -> None:
    raise RuntimeError("DSS_IMMUTABLE_HISTORY_MUST_NOT_BE_DELETED")
