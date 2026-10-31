"""Create the initial Zone Ingestion canonical schema.

Revision ID: 20260901_0001
Revises:
Create Date: 2026-09-01
"""

from __future__ import annotations

from alembic import op

revision = "20260901_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE zone_catalog (
            zone_name VARCHAR(253) PRIMARY KEY,
            delegated BOOLEAN NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT true,
            iana_revision VARCHAR(32) NOT NULL,
            zone_type VARCHAR(128),
            manager_name TEXT,
            delegation_url TEXT,
            catalog_refreshed_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE TABLE tld_catalog_snapshot (
            snapshot_id VARCHAR(160) PRIMARY KEY,
            iana_revision VARCHAR(32) NOT NULL UNIQUE,
            content_digest VARCHAR(71) NOT NULL UNIQUE,
            entry_count INTEGER NOT NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_tld_catalog_entry_count CHECK (entry_count > 0)
        );
        CREATE TABLE zone_access_grant (
            grant_id VARCHAR(160) PRIMARY KEY,
            zone_name VARCHAR(253) NOT NULL REFERENCES zone_catalog(zone_name),
            provider VARCHAR(32) NOT NULL,
            valid_from TIMESTAMPTZ NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            minimum_interval_seconds INTEGER NOT NULL,
            state VARCHAR(32) NOT NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_grant_min_interval
                CHECK (minimum_interval_seconds >= 86400),
            CONSTRAINT ck_grant_time_range CHECK (expires_at > valid_from),
            CONSTRAINT uq_zone_grant_provider UNIQUE (zone_name, provider)
        );
        CREATE TABLE zone_revision (
            revision_id VARCHAR(160) PRIMARY KEY,
            zone_name VARCHAR(253) NOT NULL REFERENCES zone_catalog(zone_name),
            provider_revision VARCHAR(512) NOT NULL,
            previous_revision_id VARCHAR(160) REFERENCES zone_revision(revision_id),
            state VARCHAR(32) NOT NULL,
            raw_path TEXT,
            raw_digest VARCHAR(71),
            raw_size INTEGER,
            raw_gzip_encoded BOOLEAN,
            normalized_object_key TEXT,
            normalized_digest VARCHAR(71),
            delegation_count INTEGER,
            nameserver_record_count INTEGER,
            rejected_record_count INTEGER,
            next_checkpoint INTEGER NOT NULL DEFAULT 0,
            failure_code VARCHAR(128),
            failure_detail TEXT,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            committed_at TIMESTAMPTZ,
            published_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_zone_provider_revision
                UNIQUE (zone_name, provider_revision)
        );
        CREATE INDEX ix_zone_revision_state
            ON zone_revision (state, updated_at);
        CREATE INDEX ix_zone_revision_zone_started
            ON zone_revision (zone_name, started_at);
        CREATE TABLE delegation_tombstone (
            domain_name VARCHAR(253) PRIMARY KEY,
            zone_name VARCHAR(253) NOT NULL,
            removed_revision_id VARCHAR(160) NOT NULL,
            removed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            reintroduced_revision_id VARCHAR(160)
        );
        CREATE TABLE outbox_event (
            event_id VARCHAR(160) PRIMARY KEY,
            aggregate_key VARCHAR(253) NOT NULL,
            topic VARCHAR(255) NOT NULL,
            event_type VARCHAR(255) NOT NULL,
            payload JSON NOT NULL,
            payload_digest VARCHAR(71) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            published_at TIMESTAMPTZ,
            publish_attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        );
        CREATE INDEX ix_zone_outbox_pending
            ON outbox_event (published_at, created_at);
        CREATE TABLE operator_command (
            idempotency_key VARCHAR(160) PRIMARY KEY,
            request_digest VARCHAR(71) NOT NULL,
            actor_id VARCHAR(255) NOT NULL,
            action VARCHAR(64) NOT NULL,
            zone_name VARCHAR(253),
            result JSON NOT NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE TABLE service_checkpoint (
            checkpoint_name VARCHAR(128) PRIMARY KEY,
            checkpoint_value BYTEA NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE service_checkpoint;
        DROP TABLE operator_command;
        DROP TABLE outbox_event;
        DROP TABLE delegation_tombstone;
        DROP TABLE zone_revision;
        DROP TABLE zone_access_grant;
        DROP TABLE tld_catalog_snapshot;
        DROP TABLE zone_catalog;
        """)
