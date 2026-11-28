"""Evidence, MIME, archive safety and shared collection budgets before inference."""

from __future__ import annotations

import base64
import zipfile
from typing import cast

import pytest
from research_fixtures import ORIGIN, PDF, Source, mixed_source, workbook

from deep_screening.contracts import digest, encode
from deep_screening.document_projection import (
    MAX_ATTACHMENT,
    MAX_TEXT_BYTES,
    MAX_XML_BYTES,
    XLSX,
    project,
)
from deep_screening.research import (
    Document,
    ResearchError,
    ResearchResult,
    research_site,
    verify_evidence,
)


def output(url: str, evidence: Document) -> dict[str, object]:
    return {
        "decision": "SUITABLE",
        "unknown_scope": "A bounded source sample only.",
        "candidates": [
            {
                "seed_url": evidence.url,
                "access_points": [
                    {
                        "url": url,
                        "evidence_url": evidence.url,
                        "evidence_digest": evidence.content_digest,
                    }
                ],
            }
        ],
    }


def test_collector_preserves_mime_native_bytes_and_exact_source_hashes() -> None:
    source = mixed_source()
    saved: list[tuple[Document, str]] = []

    def save(document: Document, kind: str) -> str:
        saved.append((document, kind))
        return digest(document.body)

    result = research_site(source, ORIGIN, snapshot_sink=save)
    assert len(result.documents) == 6
    assert len(source.calls) == result.request_count == 7
    assert saved[0][1] == "ROBOTS"
    model = result.model_input(ORIGIN)
    documents = cast(list[dict[str, object]], model["documents"])
    for document in documents[1:]:
        raw = base64.b64decode(cast(str, document["content_base64"]), validate=True)
        assert digest(raw) == document["content_digest"]
        assert raw == source.responses[cast(str, document["url"])][2]
    assert documents[1]["content_type"] == "application/pdf"
    assert ORIGIN + "observed.csv" in result.documents[2].links
    assert ORIGIN + "observed.csv" in result.documents[3].links
    assert "Public data" in result.documents[3].text
    assert all(d.snapshot_id for d in result.documents)
    assert not result.budget_exhausted


def test_url_must_be_observed_in_the_document_that_supplies_its_digest() -> None:
    result = research_site(mixed_source(), ORIGIN)
    csv_document = result.documents[2]
    verify_evidence(output(ORIGIN + "observed.csv", csv_document), result)
    with pytest.raises(ValueError, match="ACCESS_POINT_NOT_OBSERVED"):
        verify_evidence(output(ORIGIN + "invented.csv", csv_document), result)
    bad = output(csv_document.url, csv_document)
    candidate = cast(list[dict[str, object]], bad["candidates"])[0]
    candidate["seed_url"] = ORIGIN + "invented-seed"
    with pytest.raises(ValueError, match="SEED_NOT_OBSERVED"):
        verify_evidence(bad, result)


@pytest.mark.parametrize(
    "headers,status",
    [
        ({"x-aelev-response-truncated": "true"}, 200),
        ({"content-range": "bytes 0-49/50000"}, 206),
    ],
)
def test_partial_native_file_is_retained_but_never_forwarded_as_complete(
    headers: dict[str, str],
    status: int,
) -> None:
    source = Source(
        {ORIGIN: (status, {"content-type": "application/pdf", **headers}, PDF)}
    )
    saved: list[Document] = []

    def save(document: Document, _kind: str) -> str:
        saved.append(document)
        return digest(document.body)

    result = research_site(source, ORIGIN, snapshot_sink=save)
    assert saved[-1].body == PDF
    assert result.model_input(ORIGIN)["documents"] == []
    assert result.budget_exhausted
    with pytest.raises(ValueError, match="SEED_NOT_OBSERVED|EVIDENCE_NOT_OBSERVED"):
        verify_evidence(output(ORIGIN, saved[-1]), result)


def test_native_attachment_total_is_bounded_without_losing_source_snapshots() -> None:
    body = b"%PDF-" + b"x" * 300_000
    source = Source(
        {
            ORIGIN: (
                200,
                {"content-type": "text/html"},
                b'<a href="one.pdf">One</a><a href="two.pdf">Two</a>',
            ),
            ORIGIN + "one.pdf": (200, {"content-type": "application/pdf"}, body),
            ORIGIN + "two.pdf": (200, {"content-type": "application/pdf"}, body),
        }
    )
    saved: list[Document] = []

    def save(document: Document, _kind: str) -> str:
        saved.append(document)
        return digest(document.body)

    result = research_site(source, ORIGIN, snapshot_sink=save)
    assert len(result.documents) == 2
    documents = cast(list[dict[str, object]], result.model_input(ORIGIN)["documents"])
    assert (
        sum(
            len(base64.b64decode(cast(str, d["content_base64"])))
            for d in documents
            if "content_base64" in d
        )
        <= MAX_ATTACHMENT
    )
    assert saved[-1].url == ORIGIN + "two.pdf" and saved[-1].body == body
    assert saved[-1].blocker is None
    assert "FRONTIER_REMAINS" in str(
        result.coverage("Bounded sample.")["unknown_scope"]
    )


@pytest.mark.parametrize(
    "xml",
    [
        b'<!DOCTYPE x [<!ENTITY a SYSTEM "https://other.test/private">]><x>&a;</x>',
        '<!DOCTYPE x [<!ENTITY a "unsafe">]><x>&a;</x>'.encode("utf-16"),
        b"<x>" + b"x" * (MAX_XML_BYTES + 1) + b"</x>",
    ],
)
def test_spreadsheet_projection_rejects_dtd_and_expansion_limits(xml: bytes) -> None:
    result = project(
        ORIGIN, ORIGIN + "table.xlsx", XLSX, workbook({"xl/sharedStrings.xml": xml})
    )
    assert result.blocker == (
        "DSS_SPREADSHEET_BUDGET_EXCEEDED"
        if len(xml) > MAX_XML_BYTES
        else "DSS_DOCUMENT_PROJECTION_INVALID"
    )
    assert result.links == ()


def test_spreadsheet_does_not_enable_additional_archive_codecs() -> None:
    value = project(
        ORIGIN,
        ORIGIN + "table.xlsx",
        XLSX,
        workbook(compression=zipfile.ZIP_BZIP2),
    )
    assert value.blocker == "DSS_DOCUMENT_PROJECTION_INVALID"
    assert value.links == ()


def test_target_path_and_robots_are_enforced_before_every_redirect_fetch() -> None:
    target = ORIGIN + "area"
    source = Source(
        {
            ORIGIN
            + "robots.txt": (
                200,
                {"content-type": "text/plain"},
                b"User-agent: *\nDisallow: /area/private\n",
            ),
            target: (302, {"location": "/area/private"}, b"redirect"),
        }
    )
    with pytest.raises(ResearchError, match="ROBOTS_DISALLOWED"):
        research_site(source, target)
    assert [url for url, _ in source.calls] == [ORIGIN + "robots.txt", target]
    source.responses[target] = (302, {"location": "/area-other"}, b"redirect")
    with pytest.raises(ResearchError, match="REDIRECT_OUTSIDE_TARGET"):
        research_site(source, target)


def test_redirect_hops_do_not_reduce_the_independent_document_batch() -> None:
    root = b"".join(f'<a href="doc-{n}">Document</a>'.encode() for n in range(20))
    responses = {
        ORIGIN: (302, {"location": "/index"}, b"redirect"),
        ORIGIN + "index": (200, {"content-type": "text/html"}, root),
    }
    responses.update(
        {
            ORIGIN + f"doc-{n}": (200, {"content-type": "text/plain"}, b"Document")
            for n in range(20)
        }
    )
    source = Source(responses)
    result = research_site(source, ORIGIN)
    assert result.request_count == len(source.calls) == 11
    assert len(result.documents) == 8
    assert result.budget_exhausted


@pytest.mark.parametrize(
    "status,headers",
    [(503, {}), (429, {}), (401, {}), (403, {}), (200, {"content-encoding": "gzip"})],
)
def test_unusable_robots_does_not_silently_allow_collection(
    status: int, headers: dict[str, str]
) -> None:
    source = Source({ORIGIN + "robots.txt": (status, headers, b"unavailable")})
    with pytest.raises(ResearchError, match="ROBOTS_UNAVAILABLE"):
        research_site(source, ORIGIN)
    assert len(source.calls) == 1


@pytest.mark.parametrize("status", [404, 410])
def test_absent_robots_ignores_truncated_or_encoded_error_page(status: int) -> None:
    body = b"<html>Not found</html>\nUser-agent: *\nDisallow: /\n".ljust(65_536, b" ")
    source = Source(
        {
            ORIGIN
            + "robots.txt": (
                status,
                {
                    "content-type": "text/html",
                    "content-encoding": "gzip",
                    "x-aelev-response-truncated": "bounded",
                },
                body,
            ),
            ORIGIN: (200, {"content-type": "text/plain"}, b"Observed source material"),
        }
    )
    saved: list[Document] = []

    def save(document: Document, _kind: str) -> str:
        saved.append(document)
        return digest(document.body)

    result = research_site(source, ORIGIN, snapshot_sink=save)
    assert [url for url, _ in source.calls] == [ORIGIN + "robots.txt", ORIGIN]
    assert saved[0].status == status and saved[0].truncated
    assert saved[0].body == body
    assert len(result.documents) == 1 and result.documents[0].usable
    assert result.model_input(ORIGIN)["documents"]


@pytest.mark.parametrize("status", [200, 206])
def test_partial_successful_robots_blocks_collection(status: int) -> None:
    source = Source(
        {
            ORIGIN
            + "robots.txt": (
                status,
                {
                    "content-type": "text/plain",
                    "x-aelev-response-truncated": "bounded",
                    "content-range": "bytes 0-65535/100000",
                },
                b"User-agent: *\nAllow: /\n".ljust(65_536, b" "),
            )
        }
    )
    with pytest.raises(ResearchError, match="ROBOTS_UNAVAILABLE"):
        research_site(source, ORIGIN)
    assert len(source.calls) == 1


def test_large_unicode_and_media_fit_the_actual_encoded_input_budget() -> None:
    root = ("界" * 16_000).encode() + b"".join(
        f'<a href="doc-{n}">Doc</a>'.encode() for n in range(7)
    )
    responses = {ORIGIN: (200, {"content-type": "text/html"}, root)}
    for index in range(7):
        responses[ORIGIN + f"doc-{index}"] = (
            200,
            {"content-type": "application/pdf" if index > 3 else "text/plain"},
            b"%PDF-" + b"x" * 250_000 if index > 3 else ("界" * 16_000).encode(),
        )
    result = research_site(Source(responses), ORIGIN)
    assert len(encode(result.model_input(ORIGIN))) <= 1_040_000
    assert result.budget_exhausted


def test_long_unknown_scope_is_rejected_instead_of_silently_cut() -> None:
    with pytest.raises(ValueError, match="UNKNOWN_SCOPE_TOO_LONG"):
        ResearchResult((), 0, False).coverage("x" * 1401)


def test_redirect_aliases_reuse_the_same_immutable_source_without_refetch() -> None:
    responses = {
        ORIGIN: (
            200,
            {"content-type": "text/html"},
            b'<a href="one">One</a><a href="two">Two</a>',
        ),
        ORIGIN + "one": (302, {"location": "/data"}, b"redirect"),
        ORIGIN + "two": (302, {"location": "/data"}, b"redirect"),
        ORIGIN + "data": (200, {"content-type": "text/plain"}, b"Public data"),
    }
    result = research_site(Source(responses), ORIGIN)
    assert len(result.documents) == 2 and result.request_count == 5

    class ChangedSource(Source):
        def fetch(
            self, url: str, maximum: int = 524_288
        ) -> tuple[int, dict[str, str], bytes]:
            response = super().fetch(url, maximum)
            if url == ORIGIN + "data":
                self.responses[url] = (
                    200,
                    {"content-type": "text/plain"},
                    b"Changed data",
                )
            return response

    source = ChangedSource(responses)
    cached = research_site(source, ORIGIN)
    assert cached.documents[1].body == b"Public data"
    assert sum(url == ORIGIN + "data" for url, _ in source.calls) == 1


def test_declared_native_type_cannot_hide_a_different_byte_format() -> None:
    value = project(ORIGIN, ORIGIN + "report.pdf", "application/pdf", b"not a PDF")
    assert value.blocker == "DSS_DOCUMENT_SIGNATURE_INVALID"


def test_public_json_and_declared_text_encodings_remain_observable() -> None:
    value = project(
        ORIGIN, ORIGIN, "application/json", b'{"url":"https://example.test/data"}'
    )
    assert value.links == (ORIGIN + "data",)
    assert value.blocker is None
    encoded = "Résumé".encode("windows-1252")
    value = project(ORIGIN, ORIGIN, "text/plain; charset=windows-1252", encoded)
    assert value.text == "Résumé" and value.blocker is None
    value = project(ORIGIN, ORIGIN, "text/plain", "Document".encode("utf-16"))
    assert value.text == "Document" and value.blocker is None
    value = project(ORIGIN, ORIGIN, "text/plain", b"invalid\xffutf8")
    assert value.blocker == "DSS_DOCUMENT_PROJECTION_INVALID"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_text_projection_limit_preserves_complete_unicode_source(encoding: str) -> None:
    text = "界" * (MAX_TEXT_BYTES // 3 + 1) + ORIGIN + "beyond-projection"
    body = text.encode(encoding)
    source = Source(
        {ORIGIN: (200, {"content-type": f"text/plain; charset={encoding}"}, body)}
    )
    result = research_site(source, ORIGIN)
    document = result.documents[0]
    assert document.body == body
    assert document.content_digest == digest(body)
    assert document.usable and not document.truncated
    assert document.text == "界" * 16_000
    assert document.links == ()
    assert document.projection_limited and result.budget_exhausted
    assert result.model_input(ORIGIN)["documents"]
    assert "PROJECTION_LIMITED" in str(
        result.coverage("Bounded sample.")["unknown_scope"]
    )
