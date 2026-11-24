from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from base_screening.schema import (
    SCHEMA_HEAD,
    cascade_dispatch,
    frontier_feature_set,
    frontier_item,
    frontier_policy_decision,
    frontier_triage_result,
    metadata,
    quarantined_event,
)


def test_migration_head_matches_runtime_schema_requirement() -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
    )
    assert ScriptDirectory.from_config(config).get_current_head() == SCHEMA_HEAD


def test_active_migration_history_contains_only_current_service_schema() -> None:
    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration_names = sorted(path.name for path in versions.glob("*.py"))
    assert migration_names == [
        "20261013_0062_base_screening_baseline.py",
        "20261014_0063_triage_progress_projection.py",
        "20261015_0064_remove_placeholder_policy_source.py",
        "20261015_0065_operator_route_decisions.py",
        "20261015_0066_frontier_route_lists.py",
        "20261015_0067_pause_standby_triage.py",
        "20261015_0068_skip_recheck_ladder.py",
        "20261015_0069_current_pending_transfers.py",
        "20261015_0070_authoritative_frontier_only.py",
        "20261015_0071_drop_retired_object_counts.py",
        "20261015_0072_resolvable_input_quarantine.py",
        "20261015_0073_reconcile_owned_process_roles.py",
        "20261015_0074_current_frontier_workers.py",
        "20261016_0075_processing_completion.py",
        "20261017_0076_outbox_request_headers.py",
        "20261018_0077_skip_recheck_index_order.py",
        "20261112_0078_delivery_cancellation_audit.py",
        "20261124_0079_audited_frontier_batch.py",
    ]
    assert not any(
        token in name
        for name in migration_names
        for token in ("classifier", "trainer", "model", "learning", "label")
    )


def test_runtime_metadata_contains_only_current_base_screening_owners() -> None:
    forbidden_prefixes = (
        "classifier_",
        "operator_filter_",
        "semantic_operator_",
        "semantic_review_",
        "source_candidate",
    )
    forbidden_names = {
        "cascade_content_proof",
        "cascade_result_inbox",
        "crawler_linked_domain",
        "filter_build_handoff",
        "filter_build_handoff_address",
        "localized_placeholder_profile",
        "observed_host",
        "observed_link",
    }
    assert not {
        name
        for name in metadata.tables
        if name.startswith(forbidden_prefixes) or name in forbidden_names
    }


def test_quarantine_resolution_preserves_audit_columns() -> None:
    assert quarantined_event.c.resolved_at.nullable
    assert quarantined_event.c.resolution_code.nullable


def test_filter_stage_index_matches_the_server_read_expression() -> None:
    index = next(
        index
        for index in frontier_feature_set.indexes
        if index.name == "ix_frontier_feature_filter_stage"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "ON frontier_feature_set" in definition
    assert "features ->> 'filter_stage'" in definition
    assert not index.unique


def test_technical_recheck_index_is_partial_and_covers_diagnostics() -> None:
    index = next(
        index
        for index in frontier_item.indexes
        if index.name == "ix_frontier_technical_recheck"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert 'frontier_id COLLATE "C"' in definition
    assert "INCLUDE (next_attempt_at, last_reason_code, domain_name)" in definition
    assert "TECHNICAL_RECHECK_DEFERRED" in definition
    assert "state='EXHAUSTED'" in definition
    assert not index.unique


def test_skip_recheck_index_is_partial_and_uses_persisted_stage() -> None:
    index = next(
        index
        for index in frontier_item.indexes
        if index.name == "ix_frontier_skip_recheck"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "skip_recheck_stage, next_attempt_at" in definition
    assert "skip_recheck_stage IS NOT NULL" in definition
    assert not index.unique


def test_active_dispatch_is_unique_per_frontier_item() -> None:
    index = next(
        index
        for index in cascade_dispatch.indexes
        if index.name == "uq_cascade_dispatch_active_frontier"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "UNIQUE INDEX" in definition
    assert "ON cascade_dispatch (frontier_id)" in definition
    assert "state NOT IN ('CANCEL_PENDING','CANCELLED')" in definition
    assert index.unique


def test_incoming_age_index_matches_fifo_scope_without_worker_priority() -> None:
    index = next(
        index
        for index in frontier_item.indexes
        if index.name == "ix_frontier_incoming_age"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert 'first_seen_at, (frontier_id COLLATE "C")' in definition
    assert "triage_observed_at IS NULL" in definition
    assert "'DISCOVERED', 'RETRY_SCHEDULED', 'RUNNING', 'RECHECK'" in definition
    assert "priority" not in definition
    assert not index.unique


def test_statistics_indexes_cover_only_scalar_evidence() -> None:
    definitions = (
        (
            frontier_triage_result,
            "ix_frontier_triage_progress",
            "state, content_digest",
        ),
        (
            frontier_feature_set,
            "ix_frontier_feature_progress",
            "feature_set_id, content_digest",
        ),
        (
            frontier_policy_decision,
            "ix_frontier_policy_progress",
            "decision_id, evaluated_at",
        ),
        (
            cascade_dispatch,
            "ix_cascade_dispatch_progress",
            "frontier_id, stage, protocol",
        ),
    )
    for table, name, included in definitions:
        index = next(index for index in table.indexes if index.name == name)
        definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        assert f"INCLUDE ({included})" in definition
        assert not index.unique


def test_route_list_index_starts_with_frontier_identity() -> None:
    index = next(
        index
        for index in cascade_dispatch.indexes
        if index.name == "ix_cascade_dispatch_frontier_state"
    )
    definition = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "ON cascade_dispatch (frontier_id, state)" in definition
    assert not index.unique
