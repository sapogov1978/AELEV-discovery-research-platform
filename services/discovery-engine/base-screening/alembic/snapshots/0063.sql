-- Frozen historical schema operations; changes require a new revision.

CREATE OR REPLACE FUNCTION aelev_record_triage_completion()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO crawler_triaged_domain(
                frontier_id,first_completed_at,last_completed_at)
            VALUES(NEW.frontier_id,NEW.observed_at,NEW.observed_at)
            ON CONFLICT(frontier_id) DO NOTHING;
            IF FOUND THEN
                UPDATE crawler_triage_completion_stat
                SET completed_domains=completed_domains+1,updated_at=now()
                WHERE stat_key='TOTAL';
            ELSE
                UPDATE crawler_triaged_domain
                SET first_completed_at=least(first_completed_at,NEW.observed_at),
                    last_completed_at=greatest(last_completed_at,NEW.observed_at)
                WHERE frontier_id=NEW.frontier_id;
            END IF;
            RETURN NEW;
        END $$;

DROP TRIGGER IF EXISTS trg_aelev_triage_completion ON frontier_triage_result;

CREATE TRIGGER trg_aelev_triage_completion
        AFTER INSERT ON frontier_triage_result
        FOR EACH ROW EXECUTE FUNCTION aelev_record_triage_completion();

LOCK TABLE frontier_triage_result IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_triage_completion_stat;

DELETE FROM crawler_triaged_domain;

INSERT INTO crawler_triaged_domain(
            frontier_id,first_completed_at,last_completed_at)
        SELECT frontier_id,min(observed_at),max(observed_at)
        FROM frontier_triage_result GROUP BY frontier_id;

INSERT INTO crawler_triage_completion_stat(
            stat_key,completed_domains,updated_at)
        SELECT 'TOTAL',count(*),now() FROM crawler_triaged_domain;
