from __future__ import annotations

import pytest

from base_screening import document_text
from base_screening.document_text import (
    LANGUAGE_DETECTOR_VERSION,
    TEXT_NORMALIZER_VERSION,
    decode_document,
    response_text_metadata,
)


@pytest.mark.parametrize("content_type", ["text/html", "application/xhtml+xml"])
def test_html_decode_defers_language_detection_until_text_extraction(
    monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    def reject_detection(_value: str) -> tuple[str | None, int | None]:
        raise AssertionError("HTML decoding must not detect language from markup")

    monkeypatch.setattr(document_text, "_detect_language", reject_detection)
    content = (
        '<html lang="es-MX"><script>'
        + "const trackingConfiguration = 'English analytics'; " * 30
        + "</script><body>"
        + "Información financiera y económica. " * 10
        + "</body></html>"
    )

    document = decode_document(
        content.encode(),
        content_type=content_type,
        declared_charset="utf-8",
        content_languages=("fr",),
    )

    assert document.text == content
    assert document.declared_languages == ("fr", "es-mx")
    assert document.detected_languages == ()
    assert document.language_confidence_bps is None


@pytest.mark.parametrize("content_type", ["text/plain", "application/xml"])
def test_non_html_decode_still_detects_language_once(
    monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    inputs: list[str] = []

    def detect(value: str) -> tuple[str | None, int | None]:
        inputs.append(value)
        return "en", 9_800

    monkeypatch.setattr(document_text, "_detect_language", detect)
    text = "Public information about public services and scientific research. " * 5
    content = f"<document>{text}</document>" if content_type.endswith("xml") else text

    document = decode_document(content.encode(), content_type=content_type)

    assert inputs == [text.strip().lower()]
    assert document.detected_languages == ("en",)
    assert document.language_confidence_bps == 9_800


def test_removes_nul_before_text_can_reach_jsonb() -> None:
    document = decode_document(
        b"<html><body>public\x00 sources</body></html>",
        content_type="text/html",
        declared_charset="utf-8",
    )

    assert "\x00" not in document.text
    assert "\x00" not in document.searchable_text
    assert "public sources" in document.searchable_text
    assert TEXT_NORMALIZER_VERSION == "unicode-nfkc-casefold-v2-no-nul"


def test_decodes_declared_legacy_charset() -> None:
    document = decode_document(
        '<html lang="ru"><body>Привет</body></html>'.encode("windows-1251"),
        content_type="text/html",
        declared_charset="windows-1251",
    )

    assert document.encoding == "windows-1251"
    assert document.encoding_source == "http-content-type"
    assert document.declared_languages == ("ru",)
    assert document.detected_languages == ()
    assert document.language_confidence_bps is None
    assert "привет" in document.searchable_text


def test_response_metadata_normalizes_language_tags() -> None:
    media_type, charset, languages = response_text_metadata(
        "Text/HTML; charset=UTF-8", "tr-TR, en;q=0.5"
    )

    assert media_type == "text/html"
    assert charset == "utf-8"
    assert languages == ("tr-tr", "en")


def test_short_text_keeps_language_unknown() -> None:
    document = decode_document(b"API", content_type="text/plain")

    assert document.detected_languages == ()
    assert document.language_confidence_bps is None


def test_language_evidence_identifies_substantive_english_text() -> None:
    text = " ".join(
        [
            "The organization publishes detailed information about its services, "
            "technical systems, customer support, and current operational work."
        ]
        * 20
    )

    document = decode_document(text.encode(), content_type="text/plain")

    assert LANGUAGE_DETECTOR_VERSION == "lingua-2.2.0-high-accuracy"
    assert document.detected_languages == ("en",)


def test_url_only_xml_sitemap_does_not_invent_a_language() -> None:
    sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://www.example.com/research/reports/one</loc><lastmod>2026-09-26</lastmod></url>
      <url><loc>https://www.example.com/research/reports/two</loc><lastmod>2026-09-25</lastmod></url>
    </urlset>
    """

    document = decode_document(sitemap.encode(), content_type="application/xml")

    assert document.detected_languages == ()
    assert document.language_confidence_bps is None
    assert "research/reports" in document.searchable_text
