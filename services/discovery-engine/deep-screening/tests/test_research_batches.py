"""Recursive collection resumes immutable resources and packs independent inputs."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from research_fixtures import ORIGIN, Source

from deep_screening.contracts import digest, encode
from deep_screening.research import Document, ResearchError
from deep_screening.research_batches import (
    CachedResource,
    ResearchBatch,
    ResearchCursor,
    collect_next_batch,
    new_cursor,
)

NOW = datetime(2020, 1, 1, tzinfo=UTC)


class Interrupted(RuntimeError):
    pass


class MemoryState:
    def __init__(self, cursor: ResearchCursor) -> None:
        self.cursor = cursor
        self.resources: dict[tuple[str, str], CachedResource] = {}
        self.records: list[tuple[str, str]] = []
        self.interrupt_after: tuple[str, str] | None = None
        self.now = NOW

    def load(self, kind: str, url: str) -> CachedResource | None:
        return self.resources.get((kind, url))

    def record(
        self,
        kind: str,
        document: Document,
        fetched_at: str,
        cursor: ResearchCursor,
    ) -> Document:
        document = replace(
            document,
            snapshot_id=digest(kind.encode() + document.url.encode() + document.body),
        )
        key = (kind, document.url)
        self.resources[key] = CachedResource(document, fetched_at)
        self.records.append(key)
        self.save(cursor)
        if self.interrupt_after == key:
            self.interrupt_after = None
            raise Interrupted("after durable resource commit")
        return document

    def save(self, cursor: ResearchCursor) -> None:
        self.cursor = ResearchCursor.from_value(cursor.to_value())

    def collect(self, source: Source) -> ResearchBatch:
        return collect_next_batch(
            source,
            self.cursor,
            load_resource=self.load,
            record_resource=self.record,
            save_cursor=self.save,
            now=lambda: self.now,
        )


def state(preferred_urls: tuple[str, ...] = ()) -> MemoryState:
    return MemoryState(new_cursor(ORIGIN, preferred_urls, observed_at=NOW.isoformat()))


def html(links: tuple[str, ...]) -> tuple[int, dict[str, str], bytes]:
    body = "".join(f'<a href="{url}">Observed page</a>' for url in links).encode()
    return 200, {"content-type": "text/html"}, body or b"<p>Observed page</p>"


def assert_envelope_fits(model_input: dict[str, object]) -> None:
    envelope = {
        "schema_version": 1,
        "owner": "deep-screening",
        "task": "SENSOR_SURFACE",
        "request_id": "x" * 240,
        "release_digest": "sha256:" + "f" * 64,
        "input": model_input,
    }
    assert len(encode(envelope)) <= 1_048_576


def test_recursive_frontier_crosses_eight_documents_and_depth_one() -> None:
    urls = (ORIGIN, *(ORIGIN + f"level/{index}" for index in range(1, 19)))
    source = Source(
        {
            url: html((urls[index + 1],) if index + 1 < len(urls) else ())
            for index, url in enumerate(urls)
        }
    )
    store = state()
    batches: list[ResearchBatch] = []
    while True:
        batch = store.collect(source)
        batches.append(batch)
        assert len(batch.research.documents) <= 8
        model_input = batch.research.model_input(ORIGIN)
        assert len(encode(model_input)) <= 1_040_000
        assert_envelope_fits(model_input)
        limits = cast(dict[str, object], model_input["limits"])
        assert limits["maximum_pages"] is None
        assert limits["maximum_requests"] is None
        assert limits["maximum_depth"] is None
        assert limits["maximum_documents_per_batch"] == 8
        if batch.exhausted:
            break
        store.save(batch.cursor.after_batch())
    assert [d.url for b in batches for d in b.research.documents] == list(urls)
    assert [len(b.research.documents) for b in batches] == [8, 8, 3]
    assert max(d.depth for b in batches for d in b.research.documents) == 18
    assert batches[-1].cursor.maximum_depth_reached == 18
    assert store.cursor.maximum_depth_reached == 18
    assert len(source.calls) == len(urls) + 1
    assert all(b.research.observed_at == NOW.isoformat() for b in batches)


@pytest.mark.parametrize("resource", ["robots.txt", "", "redirected"])
def test_crash_after_any_resource_resumes_cached_bytes_without_fetch_replay(
    resource: str,
) -> None:
    source = Source(
        {
            ORIGIN: (302, {"location": "/redirected"}, b"redirect"),
            ORIGIN + "redirected": html((ORIGIN + "child",)),
            ORIGIN + "child": html(()),
        }
    )
    store = state()
    store.interrupt_after = (
        "ROBOTS" if resource == "robots.txt" else "DOCUMENT",
        ORIGIN + resource,
    )
    with pytest.raises(Interrupted):
        store.collect(source)
    batch = store.collect(source)
    assert batch.exhausted
    assert [d.url for d in batch.research.documents] == [
        ORIGIN + "redirected",
        ORIGIN + "child",
    ]
    assert len(source.calls) == 4
    assert len({url for url, _ in source.calls}) == 4
    assert all(d.snapshot_id for d in batch.research.documents)


def test_attachment_overflow_flushes_then_reuses_the_saved_resource() -> None:
    body = b"%PDF-" + b"x" * 300_000
    source = Source(
        {
            ORIGIN: html((ORIGIN + "one.pdf", ORIGIN + "two.pdf")),
            ORIGIN + "one.pdf": (200, {"content-type": "application/pdf"}, body),
            ORIGIN + "two.pdf": (200, {"content-type": "application/pdf"}, body),
        }
    )
    store = state()
    first = store.collect(source)
    assert not first.exhausted
    assert [d.url for d in first.research.documents] == [ORIGIN, ORIGIN + "one.pdf"]
    assert first.cursor.frontier[0].url == ORIGIN + "two.pdf"
    assert ("DOCUMENT", ORIGIN + "two.pdf") in store.resources
    store.save(first.cursor.after_batch())
    second = store.collect(source)
    assert second.exhausted
    assert [d.url for d in second.research.documents] == [ORIGIN + "two.pdf"]
    assert second.research.documents[0].blocker is None
    assert_envelope_fits(first.research.model_input(ORIGIN))
    assert_envelope_fits(second.research.model_input(ORIGIN))
    assert len(source.calls) == 4


def test_redirect_hops_have_no_site_global_request_cap() -> None:
    targets = tuple(ORIGIN + f"entry-{index}" for index in range(7))
    responses = {ORIGIN: html(targets)}
    for index, target in enumerate(targets):
        final = ORIGIN + f"final-{index}"
        responses[target] = (302, {"location": final}, b"redirect")
        responses[final] = html(())
    source = Source(responses)
    batch = state().collect(source)
    assert batch.exhausted
    assert len(batch.research.documents) == 8
    assert len(source.calls) == batch.research.request_count == 16


def test_stale_robots_is_refreshed_before_the_next_frontier_fetch() -> None:
    urls = tuple(ORIGIN + f"item-{index}" for index in range(9))
    source = Source({ORIGIN: html(urls), **{u: html(()) for u in urls}})
    store = state()
    batch = store.collect(source)
    store.save(batch.cursor.after_batch())
    before = list(source.calls)
    store.now += timedelta(days=1, seconds=1)
    source.responses[ORIGIN + "robots.txt"] = (
        503,
        {"content-type": "text/plain"},
        b"Unavailable",
    )
    with pytest.raises(ResearchError, match="ROBOTS_UNAVAILABLE"):
        store.collect(source)
    assert sum(url == ORIGIN + "robots.txt" for url, _ in source.calls) == 2
    assert source.calls == [*before, (ORIGIN + "robots.txt", 65_536)]
    assert store.cursor.frontier[0].url == urls[7]


def test_cursor_rejects_foreign_or_malformed_resumption_state() -> None:
    value = state().cursor.to_value()
    value["frontier"] = [{"url": "https://foreign.test/", "depth": 0}]
    with pytest.raises((ResearchError, ValueError)):
        ResearchCursor.from_value(value)
    value = state().cursor.to_value()
    value["batch_ordinal"] = True
    with pytest.raises((ResearchError, ValueError)):
        ResearchCursor.from_value(value)


def test_robots_rejection_at_deeper_path_never_fetches_the_resource() -> None:
    source = Source(
        {
            ORIGIN: html((ORIGIN + "level/one",)),
            ORIGIN + "level/one": html((ORIGIN + "private/three",)),
            ORIGIN
            + "robots.txt": (
                200,
                {"content-type": "text/plain"},
                b"User-agent: *\nDisallow: /private/\n",
            ),
        }
    )
    batch = state().collect(source)
    assert batch.exhausted
    assert ORIGIN + "private/three" not in [url for url, _ in source.calls]
    assert {"url": ORIGIN + "private/three", "reason": "ROBOTS_DISALLOWED"} in (
        batch.research.omissions
    )


def test_failed_robots_refresh_keeps_checkpoint_and_can_be_retried_safely() -> None:
    source = Source({ORIGIN: html(())})
    source.responses[ORIGIN + "robots.txt"] = (
        503,
        {"content-type": "text/plain"},
        b"Unavailable",
    )
    store = state()
    with pytest.raises(ResearchError, match="ROBOTS_UNAVAILABLE"):
        store.collect(source)
    assert store.cursor.frontier[0].url == ORIGIN
    source.responses[ORIGIN + "robots.txt"] = (
        200,
        {"content-type": "text/plain"},
        b"User-agent: *\nAllow: /\n",
    )
    batch = store.collect(source)
    assert batch.exhausted
    assert len(source.calls) == 3
    assert store.records[:2] == [("ROBOTS", ORIGIN + "robots.txt")] * 2


def test_input_size_flushes_instead_of_omitting_observed_material() -> None:
    targets = tuple(ORIGIN + f"document-{index}" for index in range(8))
    links = tuple(ORIGIN + f"data/{index}/" + "x" * 250 for index in range(512))

    class LongSource(Source):
        def fetch(
            self, url: str, maximum: int = 524_288
        ) -> tuple[int, dict[str, str], bytes]:
            if url not in self.responses:
                self.responses[url] = html(())
            return super().fetch(url, maximum)

    source = LongSource({ORIGIN: html(targets), **{u: html(links) for u in targets}})
    store = state()
    first = store.collect(source)
    assert not first.exhausted
    assert len(first.research.documents) < 8
    assert len(encode(first.research.model_input(ORIGIN))) <= 1_040_000
    assert_envelope_fits(first.research.model_input(ORIGIN))
    waiting = first.cursor.frontier[0].url
    assert ("DOCUMENT", waiting) in store.resources
    before = sum(url == waiting for url, _ in source.calls)
    store.save(first.cursor.after_batch())
    second = store.collect(source)
    assert second.research.documents[0].url == waiting
    assert sum(url == waiting for url, _ in source.calls) == before == 1
    assert all(
        d.blocker is None
        for d in (*first.research.documents, *second.research.documents)
    )
    assert len(encode(second.research.model_input(ORIGIN))) <= 1_040_000
    assert_envelope_fits(second.research.model_input(ORIGIN))


def test_alias_cannot_change_first_source_identity_across_batches() -> None:
    urls = tuple(ORIGIN + f"page-{index}" for index in range(8))
    alias = ORIGIN + "alias"
    source = Source(
        {
            ORIGIN: html((*urls, alias)),
            **{u: html(()) for u in urls},
            alias: (302, {"location": ORIGIN}, b"redirect"),
        }
    )
    store = state()
    first = store.collect(source)
    cached = store.resources["DOCUMENT", ORIGIN]
    changed = b"<p>Conflicting actual bytes</p>"
    store.resources["DOCUMENT", ORIGIN] = replace(
        cached,
        document=replace(cached.document, body=changed, content_digest=digest(changed)),
    )
    store.save(first.cursor.after_batch())
    with pytest.raises(ResearchError, match="SOURCE_CHANGED_DURING_RESEARCH"):
        store.collect(source)


def test_unusable_remaining_documents_exhaust_frontier_without_empty_followup() -> None:
    urls = tuple(ORIGIN + f"page-{index}" for index in range(7))
    missing = tuple(ORIGIN + f"missing-{index}" for index in range(12))
    source = Source(
        {
            ORIGIN: html((*urls, *missing)),
            **{u: html(()) for u in urls},
            **{u: (404, {"content-type": "text/plain"}, b"Not found") for u in missing},
        }
    )
    store = state()
    batch = store.collect(source)
    assert batch.exhausted
    assert len(batch.research.documents) == 8
    assert not batch.cursor.frontier
    assert all(("DOCUMENT", url) in store.resources for url in missing)
    model = batch.research.model_input(ORIGIN)
    collection = cast(dict[str, object], model["collection"])
    assert collection["omission_count"] == len(missing)
    assert len(cast(list[object], collection["omissions"])) < len(missing)


def test_global_depth_records_unusable_resources_and_survives_checkpoint() -> None:
    urls = tuple(ORIGIN + f"level-{index}" for index in range(1, 6))
    source = Source(
        {
            ORIGIN: html((urls[0],)),
            **{url: html((urls[index + 1],)) for index, url in enumerate(urls[:-1])},
            urls[-1]: (404, {"content-type": "text/plain"}, b"Not found"),
        }
    )
    store = state()
    batch = store.collect(source)
    assert batch.exhausted
    assert max(d.depth for d in batch.research.documents) == 4
    assert batch.cursor.maximum_depth_reached == 5
    assert store.cursor.maximum_depth_reached == 5
    assert batch.cursor.after_batch().maximum_depth_reached == 5


def test_cumulative_omissions_survive_while_model_projection_stays_per_batch() -> None:
    urls = (ORIGIN, *(ORIGIN + f"page-{index}" for index in range(1, 10)))
    source = Source(
        {
            url: html((urls[index + 1],) if index + 1 < len(urls) else ())
            for index, url in enumerate(urls)
        }
    )
    status, headers, body = source.responses[ORIGIN]
    source.responses[ORIGIN] = (
        status,
        {**headers, "x-aelev-response-truncated": "true"},
        body,
    )
    store = state()
    first = store.collect(source)
    assert not first.exhausted
    history = first.cursor.omissions
    assert {"url": ORIGIN, "reason": "SOURCE_TRUNCATED"} in history
    store.save(first.cursor.after_batch())
    assert store.cursor.omissions == history
    assert store.cursor.batch_start_omissions == len(history)
    second = store.collect(source)
    assert second.exhausted and second.cursor.omissions == history
    assert second.research.omission_count == 0
    assert not any(
        item["reason"] == "SOURCE_TRUNCATED" for item in second.research.omissions
    )
    assert ResearchCursor.from_value(second.cursor.to_value()).omissions == history
