"""Search masks are applied inside the selected route before pagination."""

from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from postgres_fixture import isolated_database
from sqlalchemy import text

from base_screening.repository import Repository


def test_search_masks_and_literal_metacharacters() -> None:
    with contextmanager(isolated_database)() as database:
        database.execute(
            text("""
            INSERT INTO frontier_item(frontier_id, url, domain_name, state)
            VALUES ('a', 'https://agency.gov/path?literal=%_!*',
                    'agency.gov', 'DISCOVERED'),
                   ('b', 'https://ab.gov/', 'ab.gov', 'SKIP'),
                   ('c', 'https://agency.gov.invalid/',
                    'agency.gov.invalid', 'DISCOVERED');
            INSERT INTO domain_delegation(domain_name, zone_name, active, nameservers,
                first_revision_id, last_revision_id, last_operation)
            SELECT domain_name, 'gov', true, ARRAY[]::text[], 'seed', 'seed', 'ADDED'
            FROM frontier_item;
            INSERT INTO frontier_provenance(provenance_id, frontier_id, origin_kind,
                evidence_ref, active)
            SELECT frontier_id, frontier_id, 'ZONE_INGESTION_DOMAIN', 'seed', true
            FROM frontier_item
        """)
        )
        database.commit()
        repository = Repository(
            database.engine.url.render_as_string(hide_password=False)
        )
        try:
            cases: list[tuple[str, str, set[str]]] = [
                ("*.GOV", "all", {"a", "b"}),
                ("*.gov", "incoming", {"a"}),
                ("*.gov", "rejected", {"b"}),
                ("??.gov", "all", {"b"}),
                ("agency", "all", {"a", "c"}),
                (r"https://agency.gov/path\?literal=%_!\*", "all", {"a"}),
                ("%_!", "all", {"a"}),
                (r"\*", "all", {"a"}),
                ("' OR true --", "all", set()),
            ]
            for search, scope, expected in cases:
                rows = repository.frontier_items(
                    state=None,
                    zone_name=None,
                    domain_prefix=None,
                    scope=scope,
                    search=search,
                    limit=25,
                    offset=0,
                )
                assert {row["frontier_id"] for row in rows} == expected
                assert repository.frontier_items_count(
                    state=None,
                    zone_name=None,
                    domain_prefix=None,
                    scope=scope,
                    search=search,
                ) == len(expected)
            assert (
                len(
                    repository.frontier_items(
                        state=None,
                        zone_name=None,
                        domain_prefix=None,
                        scope="all",
                        search="*.gov",
                        limit=1,
                        offset=1,
                    )
                )
                == 1
            )
            assert (
                repository.frontier_items_count(
                    state=None,
                    zone_name=None,
                    domain_prefix=None,
                    scope="all",
                    search="*.gov",
                )
                == 2
            )
            original = repository.frontier_items

            def move_between_reads(**kwargs: Any) -> tuple[dict[str, Any], ...]:
                rows = original(**kwargs)
                database.execute(text("UPDATE frontier_item SET state='SKIP'"))
                database.commit()
                return rows

            with patch.object(
                repository, "frontier_items", side_effect=move_between_reads
            ):
                rows, total = repository.frontier_page(
                    state=None,
                    zone_name=None,
                    domain_prefix=None,
                    scope="incoming",
                    search="agency",
                    limit=25,
                    offset=0,
                )
            assert len(rows) == total == 2
            assert (
                repository.frontier_items_count(
                    state=None,
                    zone_name=None,
                    domain_prefix=None,
                    scope="incoming",
                    search="agency",
                )
                == 0
            )
        finally:
            repository.close()
