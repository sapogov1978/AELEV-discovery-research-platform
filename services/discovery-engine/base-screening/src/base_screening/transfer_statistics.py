"""Rebuildable request headers; publication state stays canonical in outbox."""

from sqlalchemy import Connection, text


def install_request_header_trigger(connection: Connection) -> None:
    connection.execute(
        text("""
            CREATE OR REPLACE FUNCTION aelev_project_stage_request()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE document jsonb;
            BEGIN
                IF NEW.event_type = 'com.aelev.discovery-stage-command.v1' THEN
                    document := convert_from(NEW.payload, 'UTF8')::jsonb;
                    IF document #>> '{data,action}' = 'REQUEST'
                       AND document #>> '{data,job_id}' IS NOT NULL THEN
                        INSERT INTO outbox_stage_request(event_id, job_id)
                        VALUES(NEW.event_id, document #>> '{data,job_id}')
                        ON CONFLICT(event_id) DO UPDATE SET job_id=EXCLUDED.job_id;
                        RETURN NULL;
                    END IF;
                END IF;
                DELETE FROM outbox_stage_request WHERE event_id=NEW.event_id;
                RETURN NULL;
            END $$
        """)
    )
    connection.execute(
        text("DROP TRIGGER IF EXISTS aelev_stage_request_header ON outbox_event")
    )
    connection.execute(
        text("""
            CREATE TRIGGER aelev_stage_request_header
            AFTER INSERT OR UPDATE OF payload, event_type ON outbox_event
            FOR EACH ROW EXECUTE FUNCTION aelev_project_stage_request()
        """)
    )


def rebuild_request_headers(connection: Connection) -> None:
    """Rebuild under the owner's migration lock, without changing source bytes."""
    connection.execute(text("DELETE FROM outbox_stage_request"))
    connection.execute(
        text("""
            WITH headers AS MATERIALIZED (
                SELECT event.event_id, header.job_id, header.action
                FROM outbox_event AS event
                CROSS JOIN LATERAL jsonb_to_record(
                    convert_from(event.payload, 'UTF8')::jsonb -> 'data'
                ) AS header(job_id text, action text)
                WHERE event.event_type='com.aelev.discovery-stage-command.v1'
            )
            INSERT INTO outbox_stage_request(event_id, job_id)
            SELECT event_id, job_id FROM headers
            WHERE action='REQUEST' AND job_id IS NOT NULL
        """)
    )


def transfer_counts(connection: Connection) -> tuple[int, int]:
    """Count unique current requests, not cancellations or older generations."""
    row = (
        connection.execute(
            text("""
            SELECT count(DISTINCT dispatch.frontier_id)
                       FILTER (WHERE event.state='PENDING') AS pending,
                   count(DISTINCT dispatch.frontier_id)
                       FILTER (WHERE event.state='PUBLISHED') AS published
            FROM cascade_dispatch AS dispatch
            JOIN outbox_stage_request AS request ON request.job_id=dispatch.job_id
            JOIN outbox_event AS event
              ON event.event_id=request.event_id
             AND event.partition_key=dispatch.frontier_id
             AND event.event_type='com.aelev.discovery-stage-command.v1'
             AND event.state IN ('PENDING','PUBLISHED')
            WHERE dispatch.state NOT IN ('CANCEL_PENDING','CANCELLED')
        """)
        )
        .mappings()
        .one()
    )
    return int(row["pending"]), int(row["published"])
