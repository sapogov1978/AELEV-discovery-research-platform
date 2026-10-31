-- Frozen historical schema operations; changes require a new revision.

CREATE TABLE IF NOT EXISTS outbox_stage_request (
	event_id VARCHAR(160) NOT NULL,
	job_id TEXT NOT NULL,
	PRIMARY KEY (event_id),
	FOREIGN KEY(event_id) REFERENCES outbox_event (event_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_outbox_stage_request_job_id ON outbox_stage_request (job_id);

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
            END $$;

DROP TRIGGER IF EXISTS aelev_stage_request_header ON outbox_event;

CREATE TRIGGER aelev_stage_request_header
            AFTER INSERT OR UPDATE OF payload, event_type ON outbox_event
            FOR EACH ROW EXECUTE FUNCTION aelev_project_stage_request();

DELETE FROM outbox_stage_request;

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
            WHERE action='REQUEST' AND job_id IS NOT NULL;
