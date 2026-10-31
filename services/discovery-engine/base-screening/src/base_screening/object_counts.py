"""Atomic owner-local counts of retained technical objects, without rescans."""

from sqlalchemy import Connection, text

OBJECT_TABLES = {
    "accepted_events": "inbox_event",
    "quarantined_events": "quarantined_event",
    "snapshots": "document_snapshot",
    "feature_sets": "frontier_feature_set",
}


def install_object_count_triggers(connection: Connection) -> None:
    connection.execute(
        text("""
      CREATE OR REPLACE FUNCTION aelev_count_retained_object()
      RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
        VALUES(pg_backend_pid(),TG_ARGV[0],CASE WHEN TG_OP='INSERT' THEN 1 ELSE -1 END)
        ON CONFLICT(backend_pid,metric) DO UPDATE SET
          item_delta=crawler_object_count_delta.item_delta+EXCLUDED.item_delta,
          updated_at=now();
        RETURN NULL;
      END $$
    """)
    )
    connection.execute(
        text("""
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
      END $$
    """)
    )
    for metric, table in OBJECT_TABLES.items():
        connection.execute(
            text(f"DROP TRIGGER IF EXISTS aelev_count_{table} ON {table}")
        )
        if table == "quarantined_event":
            connection.execute(
                text("""
                  CREATE TRIGGER aelev_count_quarantined_event
                  AFTER INSERT OR DELETE OR UPDATE OF resolved_at
                  ON quarantined_event FOR EACH ROW
                  EXECUTE FUNCTION aelev_count_active_quarantine()
                """)
            )
            continue
        connection.execute(
            text(f"""
          CREATE TRIGGER aelev_count_{table} AFTER INSERT OR DELETE ON {table}
          FOR EACH ROW EXECUTE FUNCTION aelev_count_retained_object('{metric}')
        """)
        )


def rebuild_object_counts(connection: Connection) -> None:
    tables = ",".join(OBJECT_TABLES.values())
    connection.execute(text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE"))
    connection.execute(text("DELETE FROM crawler_object_count_delta"))
    for metric, table in OBJECT_TABLES.items():
        predicate = " WHERE resolved_at IS NULL" if table == "quarantined_event" else ""
        connection.execute(
            text(f"""
          INSERT INTO crawler_object_count_delta(backend_pid,metric,item_delta)
          SELECT pg_backend_pid(),:metric,count(*) FROM {table}{predicate}
        """),
            {"metric": metric},
        )


def object_counts(connection: Connection) -> dict[str, int]:
    result: dict[str, int] = dict.fromkeys(OBJECT_TABLES, 0)
    for row in connection.execute(
        text("""
      SELECT metric,sum(item_delta)::bigint AS total
      FROM crawler_object_count_delta GROUP BY metric
    """)
    ).mappings():
        if row["metric"] not in result or int(row["total"]) < 0:
            raise RuntimeError("OBJECT_COUNT_PROJECTION_INVALID")
        result[row["metric"]] = int(row["total"])
    return result
