"""Rebuildable owner-local projection, never a second retry schedule."""

from sqlalchemy import Connection, text


def install_schedule_trigger(connection: Connection) -> None:
    connection.execute(
        text("""
        CREATE OR REPLACE FUNCTION aelev_project_technical_recheck()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                DELETE FROM crawler_technical_recheck_schedule
                WHERE frontier_id=OLD.frontier_id;
                RETURN OLD;
            END IF;
            IF NEW.state='RECHECK'
                AND NEW.last_reason_code='TECHNICAL_RECHECK_DEFERRED' THEN
                INSERT INTO crawler_technical_recheck_schedule
                    (frontier_id,domain_name,next_attempt_at)
                VALUES (NEW.frontier_id,NEW.domain_name,NEW.next_attempt_at)
                ON CONFLICT (frontier_id) DO UPDATE SET
                    domain_name=EXCLUDED.domain_name,
                    next_attempt_at=EXCLUDED.next_attempt_at;
            ELSE
                DELETE FROM crawler_technical_recheck_schedule
                WHERE frontier_id=NEW.frontier_id;
            END IF;
            RETURN NEW;
        END $$
    """)
    )
    connection.execute(
        text("""
        CREATE TRIGGER aelev_technical_recheck_projection
        AFTER INSERT OR DELETE OR UPDATE OF state,last_reason_code,
            next_attempt_at,domain_name ON frontier_item
        FOR EACH ROW EXECUTE FUNCTION aelev_project_technical_recheck()
    """)
    )


def rebuild_schedule(connection: Connection) -> None:
    """Serialize only a rebuild with canonical writes; preserve old snapshots."""
    connection.execute(text("LOCK TABLE frontier_item IN SHARE ROW EXCLUSIVE MODE"))
    connection.execute(text("DELETE FROM crawler_technical_recheck_schedule"))
    connection.execute(
        text("""
        INSERT INTO crawler_technical_recheck_schedule
            (frontier_id,domain_name,next_attempt_at)
        SELECT frontier_id,domain_name,next_attempt_at FROM frontier_item
        WHERE state='RECHECK'
            AND last_reason_code='TECHNICAL_RECHECK_DEFERRED'
    """)
    )
