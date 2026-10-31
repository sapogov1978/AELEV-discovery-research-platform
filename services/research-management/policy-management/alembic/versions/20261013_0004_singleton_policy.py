"""Replace policy families with one global policy.

Revision ID: 20261013_0004
Revises: 20261013_0003
Create Date: 2026-10-13
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "20261013_0004"
down_revision = "20261013_0003"
branch_labels = None
depends_on = None


def _digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _publication(active: dict[str, Any], sequence: int) -> tuple[str, bytes]:
    policy_ref = str(active["policy_ref"])
    publication_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"policy-publication-v2:{policy_ref}:{sequence}",
        )
    )
    now = datetime.now(UTC).isoformat()
    definition = dict(active["definition"])
    content = dict(definition["content"])
    event = {
        "specversion": "1.0",
        "id": publication_id,
        "source": "urn:aelev:policy-management",
        "type": "com.aelev.policy-published.v2",
        "time": now,
        "subject": f"policy/{policy_ref}",
        "datacontenttype": "application/json",
        "dataschema": (
            "https://schemas.aelev.dev/events/v1#/$defs/PolicyPublishedV2"
        ),
        "correlationid": publication_id,
        "causationid": publication_id,
        "traceparent": "00-"
        + hashlib.sha256(publication_id.encode()).hexdigest()[:32]
        + "-0000000000000001-01",
        "data": {
            "schema_version": "2.0.0",
            "recorded_at": now,
            "provenance": {
                "owner_context": "POLICY_MANAGEMENT",
                "producer_id": "policy-management",
                "producer_version": "0.1.0",
                "input_refs": [],
            },
            "publication_id": publication_id,
            "policy_ref": policy_ref,
            "source_language": definition["source_language"],
            "title": definition["title"],
            "description": definition["description"],
            "content_schema": definition["content_schema"],
            "content": {
                "schema_ref": definition["content_schema"],
                "digest": _digest(_canonical(content)),
                "value": content,
            },
            "line_paths": definition["line_paths"],
            "lines": definition["lines"],
            "activated_at": active["activated_at"].isoformat(),
        },
    }
    return publication_id, _canonical(event)


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text("LOCK TABLE policy_version IN SHARE ROW EXCLUSIVE MODE"))
    keys = connection.execute(
        sa.text("SELECT DISTINCT policy_key FROM policy_version")
    ).scalars().all()
    if len(keys) > 1:
        raise RuntimeError("PMS_SINGLETON_MIGRATION_MULTIPLE_POLICY_KEYS")

    op.drop_constraint(
        "policy_translation_line_policy_ref_target_language_fkey",
        "policy_translation_line",
        type_="foreignkey",
    )
    op.drop_constraint(
        "policy_localization_policy_ref_fkey",
        "policy_localization",
        type_="foreignkey",
    )

    rows = connection.execute(
        sa.text("SELECT policy_ref,definition FROM policy_version ORDER BY version")
    ).mappings().all()
    for row in rows:
        old_ref = str(row["policy_ref"])
        new_ref = _digest(_canonical(dict(row["definition"])))
        if old_ref == new_ref:
            continue
        connection.execute(
            sa.text(
                "UPDATE policy_translation_line SET policy_ref=:new "
                "WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        localizations = connection.execute(
            sa.text(
                "SELECT target_language,translated_lines,localization_ref "
                "FROM policy_localization "
                "WHERE policy_ref=:old"
            ),
            {"old": old_ref},
        ).mappings().all()
        for localization in localizations:
            if localization["localization_ref"] is None:
                continue
            lines = localization["translated_lines"] or []
            localization_ref = _digest(
                _canonical(
                    {
                        "policy_ref": new_ref,
                        "target_language": localization["target_language"],
                        "lines": lines,
                    }
                )
            )
            connection.execute(
                sa.text(
                    "UPDATE policy_localization SET localization_ref=:localization "
                    "WHERE policy_ref=:old AND target_language=:language"
                ),
                {
                    "old": old_ref,
                    "language": localization["target_language"],
                    "localization": localization_ref,
                },
            )
        connection.execute(
            sa.text(
                "UPDATE policy_localization SET policy_ref=:new WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        connection.execute(
            sa.text(
                "UPDATE localization_request SET policy_ref=:new WHERE policy_ref=:old"
            ),
            {"old": old_ref, "new": new_ref},
        )
        connection.execute(
            sa.text("UPDATE policy_version SET policy_ref=:new WHERE policy_ref=:old"),
            {"old": old_ref, "new": new_ref},
        )

    op.create_foreign_key(
        "policy_localization_policy_ref_fkey",
        "policy_localization",
        "policy_version",
        ["policy_ref"],
        ["policy_ref"],
    )
    op.create_foreign_key(
        "policy_translation_line_policy_ref_target_language_fkey",
        "policy_translation_line",
        "policy_localization",
        ["policy_ref", "target_language"],
        ["policy_ref", "target_language"],
        ondelete="CASCADE",
    )

    op.create_table(
        "policy_control",
        sa.Column("singleton", sa.Boolean(), primary_key=True),
        sa.Column("activation_sequence", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("singleton", name="ck_policy_control_singleton"),
    )
    sequence = int(
        connection.execute(
            sa.text("SELECT COALESCE(MAX(activation_sequence),0) FROM policy_stream")
        ).scalar_one()
    )
    connection.execute(
        sa.text(
            "INSERT INTO policy_control(singleton,activation_sequence) "
            "VALUES(true,:sequence)"
        ),
        {"sequence": sequence},
    )
    op.drop_index("uq_policy_active", table_name="policy_version")
    op.drop_constraint("uq_policy_version", "policy_version", type_="unique")
    op.drop_column("localization_request", "policy_key")
    op.drop_column("policy_version", "policy_key")
    op.drop_table("policy_stream")
    op.create_unique_constraint(
        "uq_policy_version_number", "policy_version", ["version"]
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_policy_active ON policy_version (state) "
        "WHERE state='ACTIVE'"
    )

    active = connection.execute(
        sa.text("SELECT * FROM policy_version WHERE state='ACTIVE'")
    ).mappings().one_or_none()
    if active is not None:
        publication_id, raw = _publication(dict(active), sequence)
        connection.execute(
            sa.text("""
                INSERT INTO outbox_event(
                    event_id,event_type,topic,partition_key,payload_digest,payload
                ) VALUES(
                    :id,'PolicyPublishedV2','policy.published.v2',:key,:digest,:payload
                ) ON CONFLICT(event_id) DO NOTHING
            """),
            {
                "id": publication_id,
                "key": active["policy_ref"],
                "digest": _digest(raw),
                "payload": raw,
            },
        )


def downgrade() -> None:
    op.drop_index("uq_policy_active", table_name="policy_version")
    op.drop_constraint(
        "uq_policy_version_number", "policy_version", type_="unique"
    )
    op.add_column(
        "policy_version",
        sa.Column(
            "policy_key", sa.String(160), nullable=False, server_default="policy"
        ),
    )
    op.add_column(
        "localization_request",
        sa.Column(
            "policy_key", sa.String(160), nullable=False, server_default="policy"
        ),
    )
    op.create_unique_constraint(
        "uq_policy_version", "policy_version", ["policy_key", "version"]
    )
    op.create_index(
        "uq_policy_active",
        "policy_version",
        ["policy_key"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE'"),
    )
    op.create_table(
        "policy_stream",
        sa.Column("policy_key", sa.String(160), primary_key=True),
        sa.Column("activation_sequence", sa.BigInteger(), nullable=False),
    )
    op.execute(
        "INSERT INTO policy_stream(policy_key,activation_sequence) "
        "SELECT 'policy',activation_sequence FROM policy_control"
    )
    op.drop_table("policy_control")
