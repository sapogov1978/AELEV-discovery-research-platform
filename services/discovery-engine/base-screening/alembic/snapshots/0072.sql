-- Frozen historical schema operations; changes require a new revision.

CREATE OR REPLACE FUNCTION aelev_count_retained_object()
      RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
        VALUES(pg_backend_pid(),TG_ARGV[0],CASE WHEN TG_OP='INSERT' THEN 1 ELSE -1 END)
        ON CONFLICT(backend_pid,metric) DO UPDATE SET
          item_delta=crawler_object_count_delta.item_delta+EXCLUDED.item_delta,
          updated_at=now();
        RETURN NULL;
      END $$;

CREATE OR REPLACE FUNCTION aelev_count_active_quarantine()
      RETURNS trigger LANGUAGE plpgsql AS $$
      DECLARE delta bigint := 0;
      BEGIN
        IF TG_OP='INSERT' AND NEW.resolved_at IS NULL THEN
          delta := 1;
        ELSIF TG_OP='DELETE' AND OLD.resolved_at IS NULL THEN
          delta := -1;
        ELSIF TG_OP='UPDATE' THEN
          IF OLD.resolved_at IS NULL AND NEW.resolved_at IS NOT NULL THEN
            delta := -1;
          ELSIF OLD.resolved_at IS NOT NULL AND NEW.resolved_at IS NULL THEN
            delta := 1;
          END IF;
        END IF;
        IF delta <> 0 THEN
          INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          VALUES(pg_backend_pid(),'quarantined_events',delta)
          ON CONFLICT(backend_pid,metric) DO UPDATE SET
            item_delta=crawler_object_count_delta.item_delta+EXCLUDED.item_delta,
            updated_at=now();
        END IF;
        RETURN NULL;
      END $$;

DROP TRIGGER IF EXISTS aelev_count_inbox_event ON inbox_event;

CREATE TRIGGER aelev_count_inbox_event AFTER INSERT OR DELETE ON inbox_event
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('accepted_events');

DROP TRIGGER IF EXISTS aelev_count_quarantined_event ON quarantined_event;

CREATE TRIGGER aelev_count_quarantined_event
                  AFTER INSERT OR DELETE OR UPDATE OF resolved_at
                  ON quarantined_event FOR EACH ROW
                  EXECUTE FUNCTION aelev_count_active_quarantine();

DROP TRIGGER IF EXISTS aelev_count_document_snapshot ON document_snapshot;

CREATE TRIGGER aelev_count_document_snapshot AFTER INSERT OR DELETE ON document_snapshot
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('snapshots');

DROP TRIGGER IF EXISTS aelev_count_frontier_feature_set ON frontier_feature_set;

CREATE TRIGGER aelev_count_frontier_feature_set AFTER INSERT OR DELETE ON frontier_feature_set
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('feature_sets');

LOCK TABLE inbox_event,quarantined_event,document_snapshot,frontier_feature_set IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_object_count_delta;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'accepted_events',count(*) FROM inbox_event;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'quarantined_events',count(*) FROM quarantined_event WHERE resolved_at IS NULL;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'snapshots',count(*) FROM document_snapshot;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'feature_sets',count(*) FROM frontier_feature_set;
