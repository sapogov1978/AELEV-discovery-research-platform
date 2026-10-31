"""Owner-local completion time for the operator's mutually exclusive routes."""

from sqlalchemy import Connection, text


def install_processing_completion_trigger(connection: Connection) -> None:
    """Record completed outcomes without treating leases as completions."""
    connection.execute(
        text("""
            CREATE OR REPLACE FUNCTION aelev_record_processing_completion()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.state NOT IN (
                    'DISCOVERED', 'RUNNING', 'EXPLORING', 'RETRY_SCHEDULED'
                ) THEN
                    NEW.processing_completed_at := NEW.updated_at;
                END IF;
                RETURN NEW;
            END $$
        """)
    )
    connection.execute(
        text("""
            DROP TRIGGER IF EXISTS trg_aelev_processing_completion ON frontier_item
        """)
    )
    connection.execute(
        text("""
            CREATE TRIGGER trg_aelev_processing_completion
            BEFORE INSERT OR UPDATE OF state ON frontier_item
            FOR EACH ROW EXECUTE FUNCTION aelev_record_processing_completion()
        """)
    )
