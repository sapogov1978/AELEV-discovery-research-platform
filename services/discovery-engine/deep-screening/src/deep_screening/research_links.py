"""Soft ordering of observed links; language metadata never proves equivalence."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urljoin

from .contracts import normalize_location_url
from .document_projection import MAX_TEXT_BYTES, decode_text


class _LanguageAlternates(HTMLParser):
    def __init__(self, allowed: set[str], base: str, target: str) -> None:
        super().__init__(convert_charrefs=True)
        self.allowed = allowed
        self.base = base
        self.target = target
        self.deferred: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in {"a", "link"}:
            return
        values = dict(attrs)
        if "alternate" not in (values.get("rel") or "").casefold().split():
            return
        if not (values.get("hreflang") or "").strip() or not values.get("href"):
            return
        try:
            url = normalize_location_url(
                urljoin(self.base, str(values["href"])), self.target
            )
        except ValueError:
            return
        if url in self.allowed:
            self.deferred.add(url)


def prioritize_observed_links(
    links: tuple[str, ...],
    *,
    document_url: str,
    target_url: str,
    content_type: str,
    body: bytes,
    header: str,
) -> tuple[str, ...]:
    """Stable partition only; callers retain preferred, robots and fetch guards."""
    if not links or content_type not in {"text/html", "application/xhtml+xml"}:
        return links
    parser = _LanguageAlternates(set(links), document_url, target_url)
    try:
        source = decode_text(body, header).encode("utf-8")[:MAX_TEXT_BYTES]
        parser.feed(source.decode("utf-8", errors="ignore"))
    except ValueError:
        # Optional ordering metadata cannot turn an existing projection into
        # a new technical failure or authorize a new URL.
        return links
    return tuple(url for url in links if url not in parser.deferred) + tuple(
        url for url in links if url in parser.deferred
    )
