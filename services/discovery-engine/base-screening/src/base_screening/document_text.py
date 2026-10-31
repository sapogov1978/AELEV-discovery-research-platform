"""Deterministic decoding, Unicode normalization, and language detection."""

from __future__ import annotations

import codecs
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser

from charset_normalizer import from_bytes
from lingua import LanguageDetector, LanguageDetectorBuilder

from base_screening.observability import measured_stage

LANGUAGE_DETECTOR_VERSION = "lingua-2.2.0-high-accuracy"
TEXT_NORMALIZER_VERSION = "unicode-nfkc-casefold-v2-no-nul"
_CHARSET = re.compile(r"(?:^|;)\s*charset\s*=\s*[\"']?([^;\"'\s]+)", re.I)
_LANGUAGE_TAG = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$", re.I)
_XML_TAG = re.compile(r"<[^>]+>")
_PUBLIC_URL = re.compile(r"https?://\S+", re.I)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:t[^\s<]+)?\b", re.I)


@dataclass(frozen=True, slots=True)
class DecodedDocument:
    text: str
    searchable_text: str
    encoding: str
    encoding_source: str
    declared_languages: tuple[str, ...]
    detected_languages: tuple[str, ...]
    language_confidence_bps: int | None
    language_detector_version: str
    text_normalizer_version: str


class HtmlTextParser(HTMLParser):
    """Collect bounded human-readable HTML evidence without scripts or styles."""

    _SUPPRESSED = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.metadata: list[str] = []
        self.headings: list[str] = []
        self.text: list[str] = []
        self.machine_readable = False
        self._in_title = False
        self._in_heading = False
        self._text_bytes = 0
        self._suppressed_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value or "" for key, value in attrs}
        lowered = tag.lower()
        if lowered == "script" and values.get("type", "").lower() in {
            "application/ld+json",
            "application/json",
        }:
            self.machine_readable = True
        if lowered in self._SUPPRESSED:
            self._suppressed_depth += 1
            return
        if self._suppressed_depth:
            return
        if lowered == "title":
            self._in_title = True
        elif lowered in {"h1", "h2", "h3"}:
            self._in_heading = True
        elif lowered == "meta":
            metadata_key = (
                values.get("name") or values.get("property") or ""
            ).casefold()
            if values.get("content") and metadata_key in {
                "description",
                "keywords",
                "og:title",
                "og:description",
                "twitter:title",
                "twitter:description",
            }:
                self.metadata.append(values["content"])
        elif lowered == "link" and values.get("type", "").lower() in {
            "application/rss+xml",
            "application/atom+xml",
        }:
            self.machine_readable = True

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in self._SUPPRESSED:
            self._suppressed_depth = max(0, self._suppressed_depth - 1)
            return
        if self._suppressed_depth:
            return
        if lowered == "title":
            self._in_title = False
        elif lowered in {"h1", "h2", "h3"}:
            self._in_heading = False

    def handle_data(self, data: str) -> None:
        if self._suppressed_depth:
            return
        value = data.strip()
        if not value:
            return
        if self._in_title:
            self.title = f"{self.title} {value}".strip()
        if self._in_heading and len(self.headings) < 40:
            self.headings.append(value[:500])
        if self._text_bytes < 80_000:
            self.text.append(value)
            self._text_bytes += len(value)


class _HtmlLanguageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.languages: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "html":
            return
        values = {name.lower(): value for name, value in attrs}
        if language := values.get("lang"):
            self.languages.extend(_language_tags(language))


def response_text_metadata(
    content_type: str, content_language: str
) -> tuple[str, str | None, tuple[str, ...]]:
    """Return normalized media type, declared charset, and language tags."""
    media_type = content_type.split(";", maxsplit=1)[0].strip().lower()
    match = _CHARSET.search(content_type)
    charset = match.group(1).lower() if match else None
    return media_type, charset, _language_tags(content_language)


@measured_stage("document.decode")
def decode_document(
    content: bytes,
    *,
    content_type: str,
    declared_charset: str | None = None,
    content_languages: tuple[str, ...] = (),
) -> DecodedDocument:
    """Decode bounded bytes; HTML language detection follows text extraction."""
    encoding, source = _select_encoding(content, content_type, declared_charset)
    try:
        text = content.decode(encoding, errors="strict")
    except (LookupError, UnicodeDecodeError):
        encoding, text = _detected_encoding(content)
        source = "charset-normalizer-fallback"
    text = text.replace("\x00", " ")
    parser = _HtmlLanguageParser()
    if content_type in {"text/html", "application/xhtml+xml"}:
        parser.feed(text)
    declared = tuple(dict.fromkeys((*content_languages, *parser.languages)))
    normalized = _normalize_unicode(text)
    detected, confidence = None, None
    if content_type not in {"text/html", "application/xhtml+xml"}:
        language_text = (
            _xml_human_text(text) if content_type == "application/xml" else normalized
        )
        detected, confidence = _detect_language(language_text)
    return DecodedDocument(
        text=text,
        searchable_text=normalized,
        encoding=encoding.lower(),
        encoding_source=source,
        declared_languages=declared,
        detected_languages=((detected,) if detected else ()),
        language_confidence_bps=confidence,
        language_detector_version=LANGUAGE_DETECTOR_VERSION,
        text_normalizer_version=TEXT_NORMALIZER_VERSION,
    )


def normalize_search_text(value: str) -> str:
    """Normalize operator terms exactly as extracted document text."""
    return _normalize_unicode(value)


@measured_stage("document.language")
def detect_search_text_language(
    value: str,
) -> tuple[tuple[str, ...], int | None]:
    """Detect language from extracted human-readable text, not markup."""
    detected, confidence = _detect_language(_normalize_unicode(value))
    return ((detected,) if detected else ()), confidence


def _select_encoding(
    content: bytes, content_type: str, declared_charset: str | None
) -> tuple[str, str]:
    if content.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", "bom"
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32", "bom"
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", "bom"
    if declared_charset:
        return declared_charset, "http-content-type"
    if content_type in {
        "application/json",
        "application/ld+json",
        "application/xml",
        "application/rss+xml",
        "application/atom+xml",
    }:
        return "utf-8", "media-type-default"
    return _detected_encoding(content)[0], "charset-normalizer"


def _detected_encoding(content: bytes) -> tuple[str, str]:
    match = from_bytes(content).best()
    if match is None:
        return "utf-8", content.decode("utf-8", errors="replace")
    return match.encoding, str(match)


def _normalize_unicode(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _xml_human_text(value: str) -> str:
    without_markup = _XML_TAG.sub(" ", value)
    without_urls = _PUBLIC_URL.sub(" ", without_markup)
    without_dates = _ISO_DATE.sub(" ", without_urls)
    return _normalize_unicode(without_dates)


def _language_tags(value: str) -> tuple[str, ...]:
    result: list[str] = []
    for raw in value.split(","):
        tag = raw.split(";", maxsplit=1)[0].strip().replace("_", "-").lower()
        if tag and _LANGUAGE_TAG.fullmatch(tag):
            result.append(tag)
    return tuple(dict.fromkeys(result))


@lru_cache(maxsize=1)
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_spoken_languages().build()


def _detect_language(value: str) -> tuple[str | None, int | None]:
    if len(value) < 120:
        return None, None
    confidence_values = _detector().compute_language_confidence_values(value[:12_000])
    if not confidence_values:
        return None, None
    best = confidence_values[0]
    confidence = round(best.value * 10_000)
    if confidence < 5_000:
        return None, confidence
    code = best.language.iso_code_639_1
    return code.name.lower(), confidence
