from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from base_screening.environment import require_setting
from base_screening.schema import metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
config.set_main_option(
    "sqlalchemy.url", require_setting("AELEV_BSS_DATABASE_URL").replace("%", "%%")
)

_SQL_MANAGED_INDEXES = frozenset(
    {
        # Created by the shared delivery schema helper rather than this metadata.
        "ix_delivery_ack_original",
        "ix_delivery_archive_receipt_cover",
        "ix_delivery_incoming_receipt_cover",
        "ix_delivery_stream_receipt_cover",
        # PostgreSQL reflection omits the explicit C collation from these
        # expressions even though it is present in the canonical metadata.
        "ix_frontier_incoming_age",
        "ix_frontier_rejected_recent",
        "ix_frontier_technical_recheck",
    }
)

_RETIRED_TABLES = frozenset(
    {
        # ADR-0129 retains the old crawler/model/label/handoff history without
        # runtime metadata. Autogenerate must not propose deleting that data.
        "cascade_content_proof",
        "cascade_result_inbox",
        "classifier_learned_lexicon_release",
        "classifier_learning_batch",
        "classifier_learning_signal",
        "classifier_release_bundle",
        "classifier_runtime_attestation",
        "classifier_selection_result",
        "classifier_trainer_artifact",
        "classifier_trainer_job",
        "classifier_training_corpus",
        "crawler_linked_domain",
        "crawler_screening_page",
        "crawler_screening_progress_delta",
        "exploration_policy_validation",
        "filter_build_handoff",
        "filter_build_handoff_address",
        "localized_placeholder_profile",
        "observed_host",
        "observed_link",
        "operator_command",
        "operator_filter_activity",
        "operator_relevance_decision",
        "semantic_operator_label",
        "semantic_review_translation",
        "source_candidate",
        "source_candidate_content_check",
        "source_candidate_decision",
        "source_candidate_evidence",
        "source_candidate_handoff_reinstatement",
        "source_candidate_handoff_revocation",
        "source_candidate_revision",
        "source_candidate_validation",
    }
)


def include_object(
    object_: object,
    name: str | None,
    type_: str,
    reflected: bool,
    compare_to: object | None,
) -> bool:
    del object_
    if type_ == "index" and name in _SQL_MANAGED_INDEXES:
        return False
    if (
        reflected
        and compare_to is None
        and type_ == "table"
        and name in _RETIRED_TABLES
    ):
        return False
    if reflected and compare_to is None and type_ == "column" and name == "links_found":
        return False
    return not (
        reflected
        and compare_to is None
        and name is not None
        and name.startswith("legacy_")
    )


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        context.configure(
            connection=supplied_connection,
            target_metadata=metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
