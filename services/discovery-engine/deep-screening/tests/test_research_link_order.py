"""Collection order preserves scope and budget without merging language pages."""

from __future__ import annotations

from deep_screening.document_projection import MAX_TEXT_BYTES
from deep_screening.research import (
    MAX_ATTACHMENT,
    GatewayClient,
    research_site,
)
from deep_screening.research_batches import MAX_BATCH_DOCUMENTS

ROOT = "https://example.test/"
ALTERNATIVES = tuple(ROOT + f"variant-{number}/" for number in range(5))
SURFACES = tuple(ROOT + f"surface-{number}/" for number in range(7))


def page(*, marked: bool = True, head_only: bool = False) -> bytes:
    metadata = (
        "".join(
            f'<link rel="alternate" hreflang="{language}" href="{url}">'
            for language, url in zip(
                ("es", "de", "nl", "no", "fr"), ALTERNATIVES, strict=True
            )
        )
        if marked
        else ""
    )
    if head_only:
        metadata += '<link rel="alternate" hreflang="it" href="/unobserved/">'
    anchors = "".join(
        f'<a href="{url}">{url}</a>' for url in (*ALTERNATIVES, *SURFACES)
    )
    return f"<html><head>{metadata}</head><body>{anchors}</body></html>".encode()


class MemoryGateway(GatewayClient):
    def __init__(
        self, root: bytes, *, robots: str = "User-agent: *\nAllow: /\n"
    ) -> None:
        self.root = root
        self.robots = robots.encode()
        self.calls: list[str] = []

    def fetch(
        self, url: str, maximum: int = MAX_ATTACHMENT
    ) -> tuple[int, dict[str, str], bytes]:
        self.calls.append(url)
        if url == ROOT + "robots.txt":
            return 200, {"content-type": "text/plain"}, self.robots
        body = (
            self.root
            if url == ROOT
            else f"<p>Distinct observed page {url}</p>".encode()
        )
        assert len(body) < maximum
        return 200, {"content-type": "text/html; charset=utf-8"}, body


def test_explicit_language_alternatives_do_not_take_all_content_slots() -> None:
    gateway = MemoryGateway(page())
    result = research_site(gateway, ROOT)
    assert tuple(document.url for document in result.documents) == (ROOT, *SURFACES)
    assert len(result.documents) == MAX_BATCH_DOCUMENTS
    assert result.request_count == len(gateway.calls) == 10
    assert set(ALTERNATIVES).issubset(result.documents[0].links)
    assert result.budget_exhausted


def test_preferred_language_page_stays_first_and_is_not_merged() -> None:
    gateway = MemoryGateway(page())
    result = research_site(gateway, ROOT, (ALTERNATIVES[0],))
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        ALTERNATIVES[0],
        *SURFACES[:6],
    )
    assert result.documents[0].content_digest != result.documents[1].content_digest
    assert result.request_count == len(gateway.calls) == 10


def test_without_explicit_markers_the_original_fifo_order_remains() -> None:
    result = research_site(MemoryGateway(page(marked=False)), ROOT)
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        *ALTERNATIVES,
        *SURFACES[:2],
    )


def test_head_metadata_never_adds_an_unobserved_target() -> None:
    gateway = MemoryGateway(page(head_only=True))
    result = research_site(gateway, ROOT)
    assert ROOT + "unobserved/" not in gateway.calls
    assert ROOT + "unobserved/" not in result.documents[0].links


def test_robots_and_exact_target_checks_still_precede_fetch() -> None:
    html = page() + b'<a href="https://foreign.test/outside">Outside</a>'
    gateway = MemoryGateway(html, robots="User-agent: *\nDisallow: /surface-0/\n")
    result = research_site(gateway, ROOT)
    assert SURFACES[0] not in gateway.calls
    assert not any("foreign.test" in url for url in gateway.calls)
    assert result.request_count == len(gateway.calls)
    assert len(result.documents) <= MAX_BATCH_DOCUMENTS


def test_alternate_rss_without_hreflang_keeps_its_place() -> None:
    html = (
        b'<link rel="alternate" type="application/rss+xml" href="/feed/">'
        b'<a href="/feed/">Feed</a><a href="/surface/">Surface</a>'
    )
    result = research_site(MemoryGateway(html), ROOT)
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        ROOT + "feed/",
        ROOT + "surface/",
    )


def test_hreflang_alone_does_not_change_fifo() -> None:
    html = (
        b'<link hreflang="es" href="/variant/">'
        b'<a href="/variant/">Variant</a><a href="/surface/">Surface</a>'
    )
    result = research_site(MemoryGateway(html), ROOT)
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        ROOT + "variant/",
        ROOT + "surface/",
    )


def test_explicit_tokens_are_case_insensitive_and_whitespace_separated() -> None:
    html = (
        b'<link REL="copyright  ALTERNATE" HREFLANG="es" HREF="/variant/">'
        b'<a href="/variant/">Variant</a><a href="/surface/">Surface</a>'
    )
    result = research_site(MemoryGateway(html), ROOT)
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        ROOT + "surface/",
        ROOT + "variant/",
    )


def test_metadata_beyond_the_existing_projection_cannot_change_order() -> None:
    html = (
        b'<a href="/variant/">Variant</a><a href="/surface/">Surface</a>'
        + b" " * MAX_TEXT_BYTES
        + b'<link rel="alternate" hreflang="es" href="/variant/">'
    )
    result = research_site(MemoryGateway(html), ROOT)
    assert tuple(document.url for document in result.documents) == (
        ROOT,
        ROOT + "variant/",
        ROOT + "surface/",
    )
