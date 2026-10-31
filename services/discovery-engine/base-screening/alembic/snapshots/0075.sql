-- Frozen historical schema operations; changes require a new revision.

CREATE OR REPLACE FUNCTION aelev_record_processing_completion()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.state NOT IN (
                    'DISCOVERED', 'RUNNING', 'EXPLORING', 'RETRY_SCHEDULED'
                ) THEN
                    NEW.processing_completed_at := NEW.updated_at;
                END IF;
                RETURN NEW;
            END $$;

DROP TRIGGER IF EXISTS trg_aelev_processing_completion ON frontier_item;

CREATE TRIGGER trg_aelev_processing_completion
            BEFORE INSERT OR UPDATE OF state ON frontier_item
            FOR EACH ROW EXECUTE FUNCTION aelev_record_processing_completion();
