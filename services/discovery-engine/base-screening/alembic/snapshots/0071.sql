-- Frozen historical schema operations; changes require a new revision.

LOCK TABLE inbox_event,quarantined_event,document_snapshot,frontier_feature_set IN SHARE ROW EXCLUSIVE MODE;

DELETE FROM crawler_object_count_delta;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'accepted_events',count(*) FROM inbox_event;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'quarantined_events',count(*) FROM quarantined_event;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'snapshots',count(*) FROM document_snapshot;

INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),'feature_sets',count(*) FROM frontier_feature_set;
