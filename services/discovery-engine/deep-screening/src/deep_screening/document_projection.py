"""Bounded source projections; binary interpretation stays behind the task port."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from email.message import Message
from html.parser import HTMLParser
from urllib.parse import urljoin
from xml.parsers import expat

from .contracts import normalize_location_url

MAX_TEXT = 16_000
MAX_TEXT_BYTES = 131_072
MAX_HTML_BYTES = 524_288
MAX_LINKS = 512
MAX_ATTACHMENT = 524_288
MAX_ZIP_MEMBERS = 512
MAX_XML_BYTES = 262_144
MAX_ZIP_TOTAL = 4 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NATIVE_TYPES = frozenset(
    {
        "application/pdf",
        "text/csv",
        "text/tab-separated-values",
        "application/vnd.ms-excel",
        XLSX,
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)
TEXT_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/json",
        "application/ld+json",
        "application/xml",
        "text/xml",
        "application/rss+xml",
        "application/atom+xml",
    }
)
URL = re.compile(r"https?://[^\s<>\"'\\\[\]{}()]{1,4096}")


@dataclass(frozen=True)
class Projection:
    content_type: str
    text: str
    links: tuple[str, ...]
    limited: bool = False
    blocker: str | None = None


def media_type(header: str, body: bytes) -> str:
    value = header.split(";", 1)[0].strip().lower()
    if value in {"text/x-csv", "application/csv"}:
        return "text/csv"
    if value not in {"", "application/octet-stream"}:
        return value
    if body.startswith(b"%PDF-"):
        return "application/pdf"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    if body.startswith(b"PK\x03\x04"):
        return XLSX
    if body.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "application/vnd.ms-excel"
    return value or "application/octet-stream"


def decode_text(body: bytes, header: str) -> str:
    message = Message()
    message["content-type"] = header
    encoding = message.get_content_charset()
    if not encoding:
        encoding = (
            "utf-32"
            if body.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"))
            else "utf-16"
            if body.startswith((b"\xff\xfe", b"\xfe\xff"))
            else "utf-8-sig"
        )
    try:
        return body.decode(encoding, errors="strict")
    except (LookupError, UnicodeError, TypeError):
        raise ValueError("DSS_DOCUMENT_CHARSET_INVALID") from None


class HtmlProjection(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.images: list[str] = []
        self.text: list[str] = []
        self.hidden = 0
        self.limited = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"script", "style", "noscript", "svg"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag == "a" and values.get("href"):
            if len(self.links) < MAX_LINKS:
                self.links.append(str(values["href"]))
            else:
                self.limited = True
        if tag == "img" and values.get("src"):
            if len(self.images) < MAX_LINKS:
                self.images.append(str(values["src"]))
            else:
                self.limited = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            value = " ".join(data.split())
            if value:
                self.text.append(value)


def _xml_values(raw: bytes) -> tuple[list[str], list[str]]:
    text: list[str] = []
    links: list[str] = []
    parser = expat.ParserCreate(namespace_separator="}")
    active: list[str] | None = None

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal active
        kind = name.rsplit("}", 1)[-1]
        if kind in {"t", "v", "f"}:
            active = []
        if kind == "Relationship":
            target = attrs.get("Target", "")
            if target.startswith(("http://", "https://")):
                links.append(target)

    def data(value: str) -> None:
        if active is not None:
            active.append(value)

    def end(name: str) -> None:
        nonlocal active
        if name.rsplit("}", 1)[-1] in {"t", "v", "f"} and active is not None:
            value = "".join(active)
            text.append(value)
            links.extend(URL.findall(value))
            active = None

    def no_doctype(
        _name: str, _sysid: str | None, _pubid: str | None, _internal: int
    ) -> None:
        raise ValueError("DSS_SPREADSHEET_XML_INVALID")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = data
    parser.StartDoctypeDeclHandler = no_doctype
    parser.Parse(raw, True)
    return text, links


def _xlsx(body: bytes) -> tuple[str, list[str]]:
    text: list[str] = []
    links: list[str] = []
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = archive.infolist()
        if (
            len(members) > MAX_ZIP_MEMBERS
            or len({member.filename for member in members}) != len(members)
            or sum(member.file_size for member in members) > MAX_ZIP_TOTAL
            or "xl/workbook.xml" not in archive.namelist()
        ):
            raise ValueError("DSS_SPREADSHEET_BUDGET_EXCEEDED")
        for member in members:
            name = member.filename
            if (
                member.flag_bits & 1
                or member.compress_type
                not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or ".." in name.split("/")
                or name.startswith("/")
            ):
                raise ValueError("DSS_SPREADSHEET_ARCHIVE_INVALID")
            if not (name.startswith("xl/") and name.endswith((".xml", ".rels"))):
                continue
            if member.file_size > MAX_XML_BYTES:
                raise ValueError("DSS_SPREADSHEET_BUDGET_EXCEEDED")
            raw = archive.read(member)
            if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                raise ValueError("DSS_SPREADSHEET_XML_INVALID")
            values, targets = _xml_values(raw)
            text.extend(values)
            links.extend(targets)
    return " ".join(text), links


def project(target: str, url: str, header: str, body: bytes) -> Projection:
    kind = media_type(header, body)
    links: list[str] = []
    text = ""
    limited = False
    signatures = {
        "application/pdf": b"%PDF-",
        "image/png": b"\x89PNG\r\n\x1a\n",
        "image/jpeg": b"\xff\xd8\xff",
        "application/vnd.ms-excel": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        XLSX: b"PK\x03\x04",
    }
    if kind in signatures and not body.startswith(signatures[kind]):
        return Projection(kind, "", (), blocker="DSS_DOCUMENT_SIGNATURE_INVALID")
    if kind == "image/webp" and not (body[:4] == b"RIFF" and body[8:12] == b"WEBP"):
        return Projection(kind, "", (), blocker="DSS_DOCUMENT_SIGNATURE_INVALID")
    try:
        if kind in TEXT_TYPES:
            source = decode_text(body, header)
            encoded = source.encode("utf-8")
            maximum = (
                MAX_HTML_BYTES
                if kind in {"text/html", "application/xhtml+xml"}
                else MAX_TEXT_BYTES
            )
            if len(encoded) > maximum:
                source = encoded[:maximum].decode("utf-8", errors="ignore")
                limited = True
            if kind in {"text/html", "application/xhtml+xml"}:
                parsed = HtmlProjection()
                parsed.feed(source)
                text = " ".join(parsed.text)
                links = [*parsed.links, *parsed.images]
                limited |= parsed.limited
            else:
                text = source
                links = URL.findall(source[:MAX_TEXT])
        elif kind in {"text/csv", "text/tab-separated-values"}:
            source = decode_text(body, header)
            rows = csv.reader(
                io.StringIO(source), delimiter="\t" if "tab-" in kind else ","
            )
            values: list[str] = []
            for index, row in enumerate(rows):
                if index >= 10_000:
                    limited = True
                    break
                values.extend(row)
            text = "\n".join(values)
            links = URL.findall(text[:MAX_TEXT])
        elif kind == XLSX:
            text, links = _xlsx(body)
        elif kind not in NATIVE_TYPES:
            return Projection(kind, "", (), blocker="DSS_DOCUMENT_MEDIA_UNSUPPORTED")
    except (
        ValueError,
        csv.Error,
        zipfile.BadZipFile,
        expat.ExpatError,
        RuntimeError,
    ) as error:
        reason = (
            "DSS_SPREADSHEET_BUDGET_EXCEEDED"
            if str(error) == "DSS_SPREADSHEET_BUDGET_EXCEEDED"
            else "DSS_DOCUMENT_PROJECTION_INVALID"
        )
        return Projection(kind, "", (), blocker=reason)
    normalized: list[str] = []
    seen: set[str] = set()
    for candidate in links:
        try:
            value = normalize_location_url(urljoin(url, candidate), target)
        except ValueError:
            continue
        if value not in seen:
            seen.add(value)
            normalized.append(value)
            if len(normalized) > MAX_LINKS:
                limited = True
                break
    return Projection(
        kind,
        text[:MAX_TEXT],
        tuple(normalized[:MAX_LINKS]),
        limited=limited or len(text) > MAX_TEXT or len(normalized) > MAX_LINKS,
    )
