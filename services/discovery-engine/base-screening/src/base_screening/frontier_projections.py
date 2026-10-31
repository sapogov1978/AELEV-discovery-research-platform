"""Current rebuildable counters for the Zone Ingestion screening frontier."""

from sqlalchemy import Connection, text


def install_frontier_projection_triggers(connection: Connection) -> None:
    """Install transactional projections used by overview and scheduling."""
    connection.execute(
        text("""
        CREATE OR REPLACE FUNCTION aelev_update_zone_domain_stat()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                INSERT INTO crawler_zone_domain_stat(
                    zone_name,total_delegations,active_delegations,updated_at)
                VALUES(NEW.zone_name,1,CASE WHEN NEW.active THEN 1 ELSE 0 END,now())
                ON CONFLICT(zone_name) DO UPDATE SET
                    total_delegations=crawler_zone_domain_stat.total_delegations+1,
                    active_delegations=crawler_zone_domain_stat.active_delegations
                        + CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    updated_at=now();
            ELSIF TG_OP = 'DELETE' THEN
                UPDATE crawler_zone_domain_stat SET
                    total_delegations=total_delegations-1,
                    active_delegations=active_delegations
                        - CASE WHEN OLD.active THEN 1 ELSE 0 END,
                    updated_at=now() WHERE zone_name=OLD.zone_name;
            ELSIF OLD.zone_name IS DISTINCT FROM NEW.zone_name
                  OR OLD.active IS DISTINCT FROM NEW.active THEN
                UPDATE crawler_zone_domain_stat SET
                    total_delegations=total_delegations
                        - CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    active_delegations=active_delegations
                        - CASE WHEN OLD.active THEN 1 ELSE 0 END,
                    updated_at=now() WHERE zone_name=OLD.zone_name;
                INSERT INTO crawler_zone_domain_stat(
                    zone_name,total_delegations,active_delegations,updated_at)
                VALUES(
                    NEW.zone_name,
                    CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    now())
                ON CONFLICT(zone_name) DO UPDATE SET
                    total_delegations=crawler_zone_domain_stat.total_delegations
                        + CASE WHEN OLD.zone_name<>NEW.zone_name THEN 1 ELSE 0 END,
                    active_delegations=crawler_zone_domain_stat.active_delegations
                        + CASE WHEN NEW.active THEN 1 ELSE 0 END,
                    updated_at=now();
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END $$
        """)
    )
    connection.execute(
        text("""
        CREATE OR REPLACE FUNCTION aelev_update_frontier_state_stat()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='UPDATE' AND OLD.state IS NOT DISTINCT FROM NEW.state THEN
                RETURN NEW;
            END IF;
            IF TG_OP IN ('UPDATE','DELETE') THEN
                INSERT INTO crawler_frontier_state_delta(
                    backend_pid,state,item_delta,updated_at)
                VALUES(pg_backend_pid(),OLD.state,-1,now())
                ON CONFLICT(backend_pid,state) DO UPDATE SET
                    item_delta=crawler_frontier_state_delta.item_delta-1,
                    updated_at=EXCLUDED.updated_at;
            END IF;
            IF TG_OP IN ('INSERT','UPDATE') THEN
                INSERT INTO crawler_frontier_state_delta(
                    backend_pid,state,item_delta,updated_at)
                VALUES(pg_backend_pid(),NEW.state,1,now())
                ON CONFLICT(backend_pid,state) DO UPDATE SET
                    item_delta=crawler_frontier_state_delta.item_delta+1,
                    updated_at=EXCLUDED.updated_at;
                RETURN NEW;
            END IF;
            RETURN OLD;
        END $$
        """)
    )
    connection.execute(
        text("""
        CREATE OR REPLACE FUNCTION aelev_compact_frontier_state_stat()
        RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
            LOCK TABLE frontier_item IN SHARE ROW EXCLUSIVE MODE;
            INSERT INTO crawler_frontier_state_stat(state,item_count,updated_at)
            SELECT state,sum(item_delta)::bigint,now()
            FROM crawler_frontier_state_delta GROUP BY state
            ON CONFLICT(state) DO UPDATE SET
                item_count=crawler_frontier_state_stat.item_count
                    + EXCLUDED.item_count,
                updated_at=EXCLUDED.updated_at;
            DELETE FROM crawler_frontier_state_delta;
        END $$
        """)
    )
    for trigger, table, event, function in (
        (
            "trg_aelev_zone_domain_stat",
            "domain_delegation",
            "INSERT OR UPDATE OF zone_name,active OR DELETE",
            "aelev_update_zone_domain_stat",
        ),
        (
            "trg_aelev_frontier_state_stat",
            "frontier_item",
            "INSERT OR UPDATE OF state OR DELETE",
            "aelev_update_frontier_state_stat",
        ),
    ):
        connection.execute(text(f"DROP TRIGGER IF EXISTS {trigger} ON {table}"))
        connection.execute(
            text(
                f"CREATE TRIGGER {trigger} AFTER {event} ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {function}()"
            )
        )


def rebuild_frontier_projections(connection: Connection) -> None:
    """Build exact projection state from current canonical rows."""
    connection.execute(
        text("LOCK TABLE domain_delegation,frontier_item IN SHARE ROW EXCLUSIVE MODE")
    )
    connection.execute(text("DELETE FROM crawler_zone_domain_stat"))
    connection.execute(
        text("""
        INSERT INTO crawler_zone_domain_stat(
            zone_name,total_delegations,active_delegations)
        SELECT zone_name,count(*),count(*) FILTER(WHERE active)
        FROM domain_delegation GROUP BY zone_name
        """)
    )
    connection.execute(text("DELETE FROM crawler_frontier_state_stat"))
    connection.execute(text("DELETE FROM crawler_frontier_state_delta"))
    connection.execute(
        text("""
        INSERT INTO crawler_frontier_state_stat(state,item_count)
        SELECT state,count(*) FROM frontier_item GROUP BY state
        """)
    )


def install_triage_progress_trigger(connection: Connection) -> None:
    """Maintain unique completed-frontier counters transactionally."""
    connection.execute(
        text("""
        CREATE OR REPLACE FUNCTION aelev_record_triage_completion()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM frontier_item AS item
                JOIN domain_delegation AS delegation
                  ON delegation.domain_name=item.domain_name
                 AND delegation.active
                JOIN frontier_provenance AS provenance
                  ON provenance.frontier_id=item.frontier_id
                 AND provenance.active
                 AND provenance.origin_kind='ZONE_INGESTION_DOMAIN'
                WHERE item.frontier_id=NEW.frontier_id
            ) THEN
                RETURN NEW;
            END IF;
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
        END $$
        """)
    )
    connection.execute(
        text(
            "DROP TRIGGER IF EXISTS trg_aelev_triage_completion "
            "ON frontier_triage_result"
        )
    )
    connection.execute(
        text("""
        CREATE TRIGGER trg_aelev_triage_completion
        AFTER INSERT ON frontier_triage_result
        FOR EACH ROW EXECUTE FUNCTION aelev_record_triage_completion()
        """)
    )


def rebuild_triage_progress_projection(connection: Connection) -> None:
    """Rebuild exact completion history before enabling overview reads."""
    connection.execute(
        text("LOCK TABLE frontier_triage_result IN SHARE ROW EXCLUSIVE MODE")
    )
    connection.execute(text("DELETE FROM crawler_triage_completion_stat"))
    connection.execute(text("DELETE FROM crawler_triaged_domain"))
    connection.execute(
        text("""
        INSERT INTO crawler_triaged_domain(
            frontier_id,first_completed_at,last_completed_at)
        SELECT result.frontier_id,min(result.observed_at),max(result.observed_at)
        FROM frontier_triage_result AS result
        JOIN frontier_item AS item
          ON item.frontier_id=result.frontier_id
        JOIN domain_delegation AS delegation
          ON delegation.domain_name=item.domain_name
         AND delegation.active
        WHERE EXISTS (
            SELECT 1
            FROM frontier_provenance AS provenance
            WHERE provenance.frontier_id=result.frontier_id
              AND provenance.active
              AND provenance.origin_kind='ZONE_INGESTION_DOMAIN'
        )
        GROUP BY result.frontier_id
        """)
    )
    connection.execute(
        text("""
        INSERT INTO crawler_triage_completion_stat(
            stat_key,completed_domains,updated_at)
        SELECT 'TOTAL',count(*),now() FROM crawler_triaged_domain
        """)
    )
