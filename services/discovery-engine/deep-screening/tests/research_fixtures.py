"""Synthetic document transport material; never live model-quality evidence."""

from __future__ import annotations

import io
import zipfile

from deep_screening.document_projection import XLSX
from deep_screening.research import GatewayClient

ORIGIN = "https://example.test/"
PDF = b"%PDF-1.7\nsynthetic bounded transport fixture\n%%EOF"
PNG = b"\x89PNG\r\n\x1a\nsynthetic bounded transport fixture"


def workbook(
    extra: dict[str, bytes] | None = None,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    files = {
        "xl/workbook.xml": b'<workbook xmlns="urn:sheet"><sheets/></workbook>',
        "xl/sharedStrings.xml": (
            b"<sst><si><t>Public data</t></si>"
            b"<si><t>https://example.test/data.csv</t></si></sst>"
        ),
        "xl/worksheets/sheet1.xml": (
            b'<worksheet><sheetData><row><c t="s"><v>0</v></c>'
            b'<c t="s"><v>1</v></c></row></sheetData></worksheet>'
        ),
        "xl/worksheets/_rels/sheet1.xml.rels": (
            b'<Relationships><Relationship Target="https://example.test/observed.csv" '
            b'TargetMode="External"/></Relationships>'
        ),
    }
    files.update(extra or {})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return stream.getvalue()


class Source(GatewayClient):
    def __init__(self, responses: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.responses = {
            ORIGIN
            + "robots.txt": (
                200,
                {"content-type": "text/plain"},
                b"User-agent: *\nAllow: /\n",
            ),
            **responses,
        }
        self.calls: list[tuple[str, int]] = []

    def fetch(
        self, url: str, maximum: int = 524_288
    ) -> tuple[int, dict[str, str], bytes]:
        self.calls.append((url, maximum))
        status, headers, body = self.responses[url]
        assert len(body) <= maximum
        return status, {**headers, "x-aelev-egress-result": "ALLOWED"}, body


def mixed_source() -> Source:
    return Source(
        {
            ORIGIN: (
                200,
                {"content-type": "text/html; charset=utf-8"},
                b'<a href="report.pdf">Report</a><a href="data.csv">Data</a>'
                b'<a href="table.xlsx">Table</a><img src="image.png">',
            ),
            ORIGIN + "report.pdf": (200, {"content-type": "application/pdf"}, PDF),
            ORIGIN
            + "data.csv": (
                200,
                {"content-type": "text/csv"},
                b"name,url\nPublic,https://example.test/observed.csv\n",
            ),
            ORIGIN + "table.xlsx": (200, {"content-type": XLSX}, workbook()),
            ORIGIN + "image.png": (200, {"content-type": "image/png"}, PNG),
            ORIGIN
            + "observed.csv": (
                200,
                {"content-type": "text/csv"},
                b"label,value\nObserved,42\n",
            ),
        }
    )
