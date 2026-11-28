"""HTML source parsing remains separate from bounded visible model material."""

from __future__ import annotations

import pytest
from research_fixtures import ORIGIN, Source

from deep_screening import document_projection
from deep_screening.contracts import digest
from deep_screening.document_projection import MAX_LINKS, MAX_TEXT, project
from deep_screening.research import research_site

HTML_PARSE_BYTES = 524_288


def large_head(hidden_tag: str = "style") -> str:
    return (
        "<html><head><title>Public source</title>"
        f"<{hidden_tag}>" + "hidden material " * 10_000 + f"</{hidden_tag}>"
        "</head><body>"
    )


@pytest.mark.parametrize("content_type", ["text/html", "application/xhtml+xml"])
@pytest.mark.parametrize("hidden_tag", ["style", "script"])
def test_body_after_large_hidden_head_is_observable(
    content_type: str, hidden_tag: str
) -> None:
    body = (
        large_head(hidden_tag)
        + '<p>Current public record.</p><a href="/updates">Updates</a></body></html>'
    ).encode()
    assert 131_072 < len(body) < HTML_PARSE_BYTES

    value = project(ORIGIN, ORIGIN, content_type, body)

    assert value.text == "Public source Current public record. Updates"
    assert value.links == (ORIGIN + "updates",)
    assert not value.limited
    assert value.blocker is None


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_large_html_head_uses_normalized_utf8_source(encoding: str) -> None:
    source = (
        "<html><head><style>"
        + "界" * 45_000
        + '</style></head><body><p>Résumé</p><a href="/record">Record</a></body></html>'
    )
    body = source.encode(encoding)
    assert len(body) < HTML_PARSE_BYTES

    value = project(ORIGIN, ORIGIN, f"text/html; charset={encoding}", body)

    assert value.text == "Résumé Record"
    assert value.links == (ORIGIN + "record",)
    assert not value.limited
    assert value.blocker is None


@pytest.mark.parametrize("content_type", ["text/html", "application/xhtml+xml"])
def test_html_parse_cap_stops_at_a_complete_utf8_character(content_type: str) -> None:
    before = "<html><head><style>"
    after = "</style></head><body><p>Boundary "
    # Leave one byte for a three-byte character: it must be omitted as a whole.
    padding = "x" * (HTML_PARSE_BYTES - len(before + after) - 1)
    body = (
        before + padding + after + '界</p><a href="/outside-cap">Unparsed</a>'
    ).encode()

    value = project(ORIGIN, ORIGIN, content_type, body)

    assert value.text == "Boundary"
    assert value.links == ()
    assert value.limited
    assert value.blocker is None


def test_larger_html_parse_window_retains_visible_text_and_link_limits() -> None:
    visible = "Visible material " * 1_000
    anchors = "".join(f'<a href="/record-{n}">Record</a>' for n in range(MAX_LINKS + 1))
    body = (large_head() + visible + anchors + "</body></html>").encode()
    assert len(body) < HTML_PARSE_BYTES

    value = project(ORIGIN, ORIGIN, "text/html", body)

    assert value.text == ("Public source " + visible)[:MAX_TEXT]
    assert value.links == tuple(ORIGIN + f"record-{n}" for n in range(MAX_LINKS))
    assert value.limited
    assert value.blocker is None


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "application/json",
        "application/ld+json",
        "application/xml",
        "text/xml",
        "application/rss+xml",
        "application/atom+xml",
    ],
)
def test_non_html_source_cap_remains_128_kib(
    content_type: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Isolate the source-byte cap so the smaller final-text cap cannot mask drift.
    monkeypatch.setattr(document_projection, "MAX_TEXT", HTML_PARSE_BYTES)
    body = ("界" * 50_000).encode()

    value = project(ORIGIN, ORIGIN, content_type, body)

    assert value.text == "界" * (131_072 // 3)
    assert value.links == ()
    assert value.limited
    assert value.blocker is None


def test_collector_retains_raw_source_and_follows_link_after_large_head() -> None:
    body = (
        large_head() + '<p>Source index.</p><a href="/record">Record</a></body></html>'
    ).encode()
    source = Source(
        {
            ORIGIN: (200, {"content-type": "text/html"}, body),
            ORIGIN + "record": (200, {"content-type": "text/plain"}, b"Public record"),
        }
    )

    result = research_site(source, ORIGIN)

    assert tuple(document.url for document in result.documents) == (
        ORIGIN,
        ORIGIN + "record",
    )
    root = result.documents[0]
    assert root.body == body
    assert root.content_digest == digest(body)
    assert not root.truncated
    assert not root.projection_limited
    assert result.request_count == len(source.calls) == 3
    assert source.calls == [
        (ORIGIN + "robots.txt", 65_536),
        (ORIGIN, 524_288),
        (ORIGIN + "record", 524_288),
    ]
