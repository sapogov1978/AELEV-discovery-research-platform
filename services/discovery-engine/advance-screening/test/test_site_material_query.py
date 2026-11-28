"""Query-bearing handoffs retain resource identity and existing fetch fences."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from advance_screening.site_material import (
    MAX_BYTES,
    MAX_CHARACTERS,
    MAX_REQUESTS,
    CollectionError,
    Response,
    expand,
    origin,
    page_url,
)

ROOT = "https://example.org/"
SEED = ROOT + "entry?tag=first&tag=second%2Fpart&space=a+b"


def case(url: str = SEED) -> dict[str, Any]:
    return {
        "kind": "OWN_QUEUE_UNLABELED",
        "site_url": url,
        "documents": [
            {"url": url, "text": "Immutable material supplied by the previous stage."}
        ],
    }


def html(value: str) -> Response:
    return Response(200, {"content-type": "text/html; charset=utf-8"}, value.encode())


def text(prefix: str, words: int = 45) -> str:
    return " ".join(f"{prefix}{index}" for index in range(words))


@pytest.mark.parametrize(
    "query",
    [
        "tag=first&tag=second%2Fpart&space=a+b",
        "tag=second%2fpart&tag=first&empty=&flag",
        "return=https%3A%2F%2Fother.example%2Fpath%3Fa%3D1&literal=%252F",
    ],
)
def test_fetch_key_preserves_literal_query_but_not_fragment(query: str) -> None:
    value = "https://EXAMPLE.org:443/entry?" + query + "#section"
    assert page_url(value) == ROOT + "entry?" + query
    assert origin(value) == ROOT


def test_query_seed_remains_immutable_and_root_navigation_has_no_query() -> None:
    supplied = case()
    before = copy.deepcopy(supplied)
    fetched: list[str] = []

    def fetch(url: str) -> Response:
        fetched.append(url)
        assert url == ROOT
        return html("<main><p>No additional links were observed.</p></main>")

    result = expand(supplied, fetch, additional_characters=MAX_CHARACTERS)
    assert supplied == before
    assert result["documents"] == before["documents"]
    assert result["collection"]["documents"][0]["url"] == SEED
    assert fetched == [ROOT]


def test_observed_query_variants_are_distinct_and_fragments_are_deduplicated() -> None:
    first = ROOT + "reports?edition=1&tag=a&tag=b%2Fc"
    second = ROOT + "reports?edition=2&tag=a&tag=b%2Fc"
    fetched: list[str] = []
    responses = {
        ROOT: html(
            '<main><a href="/reports?edition=1&amp;tag=a&amp;tag=b%2Fc#first">'
            "First report</a>"
            '<a href="/reports?edition=1&amp;tag=a&amp;tag=b%2Fc#second">'
            "Repeated first report</a>"
            '<a href="/reports?edition=2&amp;tag=a&amp;tag=b%2Fc">'
            "Second report</a></main>"
        ),
        first: html("<main><p>" + text("first") + "</p></main>"),
        second: html("<main><p>" + text("second") + "</p></main>"),
    }

    def fetch(url: str) -> Response:
        fetched.append(url)
        return responses[url]

    result = expand(case(), fetch)
    assert fetched == [ROOT, first, second]
    assert [document["url"] for document in result["documents"]] == [
        SEED,
        first,
        second,
    ]
    assert [attempt["url"] for attempt in result["collection"]["attempts"]] == fetched


def test_same_origin_redirect_keeps_query_and_does_not_fetch_fragment() -> None:
    start = ROOT + "reports?edition=start"
    final = ROOT + "reports?edition=final&filter=%2F&filter=two"
    fetched: list[str] = []
    responses = {
        ROOT: html('<main><a href="/reports?edition=start">Report</a></main>'),
        start: Response(
            302, {"location": "?edition=final&filter=%2F&filter=two#top"}, b""
        ),
        final: html("<main><p>" + text("redirected") + "</p></main>"),
    }

    def fetch(url: str) -> Response:
        fetched.append(url)
        return responses[url]

    result = expand(case(), fetch)
    assert fetched == [ROOT, start, final]
    assert result["documents"][1]["url"] == final


@pytest.mark.parametrize(
    "value",
    [
        "file:///entry?value=1",
        "ftp://example.org/entry?value=1",
        "https://user@example.org/entry?value=1",
        "https://user:secret@example.org/entry?value=1",
        "https://example.org:8443/entry?value=1",
        "https://localhost/entry?value=1",
        "https://host.local/entry?value=1",
        "https://host.internal/entry?value=1",
        "https://host.test/entry?value=1",
        "http://127.0.0.1/entry?value=1",
        "http://10.0.0.1/entry?value=1",
        "http://169.254.169.254/entry?value=1",
        "http://[::1]/entry?value=1",
        "https://example.org/entry?value=1\n",
        "https://example.org/entry?value=one\\two",
    ],
)
def test_query_does_not_relax_local_url_security_guards(value: str) -> None:
    with pytest.raises(CollectionError):
        page_url(value)


@pytest.mark.parametrize(
    "location,reason",
    [
        (
            "https://other.example.org/reports?edition=1",
            "REDIRECT_OUTSIDE_SCOPE_OR_REPEATED",
        ),
        ("http://169.254.169.254/metadata?version=1", "INVALID_REDIRECT_TARGET"),
        ("https://user@example.org/reports?edition=1", "INVALID_REDIRECT_TARGET"),
    ],
)
def test_redirect_with_query_cannot_cross_scope_or_public_address_fences(
    location: str, reason: str
) -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Response:
        fetched.append(url)
        assert url == ROOT
        return Response(302, {"location": location}, b"")

    result = expand(case(), fetch)
    assert fetched == [ROOT]
    assert len(result["documents"]) == 1
    assert result["collection"]["attempts"][0]["skipped"] == reason


def test_query_variants_do_not_expand_the_existing_request_budget() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Response:
        fetched.append(url)
        if url == ROOT:
            return html(
                "<main>"
                + "".join(
                    f'<a href="/reports?edition={index}">Report {index}</a>'
                    for index in range(MAX_REQUESTS + 2)
                )
                + "</main>"
            )
        return Response(503, {}, b"")

    result = expand(case(), fetch, additional_characters=MAX_CHARACTERS)
    assert len(fetched) == MAX_REQUESTS
    assert result["collection"]["requests"] == MAX_REQUESTS
    assert len(set(fetched)) == MAX_REQUESTS
    assert len(result["documents"]) == 1


def test_query_seed_does_not_relax_response_byte_limit() -> None:
    def fetch(url: str) -> Response:
        assert url == ROOT
        return Response(200, {"content-type": "text/html"}, b"x" * (MAX_BYTES + 1))

    with pytest.raises(CollectionError, match="RESPONSE_TOO_LARGE"):
        expand(case(), fetch)


def test_query_page_does_not_expand_additional_text_budget() -> None:
    fetched: list[str] = []
    page = ROOT + "reports?edition=1"

    def fetch(url: str) -> Response:
        fetched.append(url)
        if url == ROOT:
            return html('<main><a href="/reports?edition=1">Report</a></main>')
        assert url == page
        return html("<main><p>" + text("content", 1200) + "</p></main>")

    result = expand(case(), fetch, additional_characters=MAX_CHARACTERS)
    assert fetched == [ROOT, page]
    added = result["documents"][1]["text"]
    assert 0 < len(added) <= MAX_CHARACTERS
    assert result["collection"]["added_characters"] == len(added)
