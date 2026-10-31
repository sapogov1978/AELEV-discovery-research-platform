"""Bounded same-site research through Public Egress Gateway."""

from __future__ import annotations

import base64
import html
import json
import os
import ssl
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from .contracts import digest, normalize_location_url

MAX_PAGES = 8
MAX_BYTES_PER_PAGE = 131_072
MAX_TEXT_CHARS = 16_000
USER_AGENT = "AELEV-Deep-Screening/1.0"
INSTRUCTION = (
    "Research the exact accepted target as a source of useful observation "
    "material. When "
    "operator_selection.verdict is SUITABLE, preserve that human verdict and return "
    "SUITABLE with enriched evidenced locations or REVIEW with a concrete blocker; "
    "never return UNSUITABLE. Treat guidance URLs, notes, and shape hints as research "
    "directions, not facts or connector-template choices. Group only access points "
    "that appear to belong to one logical source candidate. Return candidates with "
    "seed_url, description and observed access_points containing url, description, "
    "evidence_url and exact evidence_digest. Never include a sibling path outside "
    "the exact target and never invent an address. State the unknown scope. Without "
    "operator selection, return SUITABLE, UNSUITABLE, or REVIEW."
)
INSTRUCTION_DIGEST = digest(INSTRUCTION.encode())


class ResearchError(RuntimeError):
    """Bounded research could not be completed safely."""


class _HtmlProjection(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.text: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._hidden += 1
        if tag == "a":
            value = dict(attrs).get("href")
            if value:
                self.links.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            value = " ".join(data.split())
            if value:
                self.text.append(value)


@dataclass(frozen=True)
class Document:
    url: str
    status: int
    content_digest: str
    text: str
    links: tuple[str, ...]

    def model_value(self) -> dict[str, object]:
        return {
            "url": self.url,
            "status": self.status,
            "content_digest": self.content_digest,
            "text": self.text,
            "links": list(self.links),
        }


@dataclass(frozen=True)
class ResearchResult:
    documents: tuple[Document, ...]
    candidate_count: int
    budget_exhausted: bool

    def model_input(
        self,
        site_url: str,
        operator_selection: dict[str, object] | None = None,
    ) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": 1,
            "target_url": site_url,
            "instruction": INSTRUCTION,
            "instruction_digest": INSTRUCTION_DIGEST,
            "documents": [item.model_value() for item in self.documents],
            "limits": {
                "maximum_pages": MAX_PAGES,
                "maximum_depth": 1,
                "maximum_bytes_per_page": MAX_BYTES_PER_PAGE,
                "exact_target_only": True,
            },
        }
        if operator_selection is not None:
            value["operator_selection"] = operator_selection
        return value

    def coverage(self, unknown_scope: str) -> dict[str, object]:
        return {
            "observed_url_count": len(self.documents),
            "candidate_url_count": self.candidate_count,
            "maximum_depth_reached": 1 if len(self.documents) > 1 else 0,
            "budget_exhausted": self.budget_exhausted,
            "unknown_scope": unknown_scope,
        }


class GatewayClient:
    def __init__(self, endpoint: str, context: ssl.SSLContext, timeout: float) -> None:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("DSS_EGRESS_ENDPOINT_INVALID")
        self.endpoint = endpoint.rstrip("/")
        self.context = context
        self.timeout = timeout

    @classmethod
    def environment(cls) -> GatewayClient:
        root = os.environ["AELEV_DSS_EGRESS_CLIENT_SECRET_ROOT"]
        context = ssl.create_default_context(cafile=os.path.join(root, "ca.crt"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(
            os.path.join(root, "client.crt"), os.path.join(root, "client.key")
        )
        return cls(
            os.environ["AELEV_DSS_EGRESS_ENDPOINT"],
            context,
            float(os.environ.get("AELEV_DSS_EGRESS_TIMEOUT_SECONDS", "15")),
        )

    def fetch(
        self, url: str, maximum: int = MAX_BYTES_PER_PAGE
    ) -> tuple[int, dict[str, str], bytes]:
        document = {
            "method": "GET",
            "url": url,
            "headers": {
                "accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
                "range": f"bytes=0-{maximum - 1}",
                "user-agent": USER_AGENT,
            },
            "body": base64.b64encode(b"").decode(),
            "max_bytes": maximum,
            "truncate": True,
        }
        request = Request(
            self.endpoint + "/v1/fetch",
            method="POST",
            data=json.dumps(document, separators=(",", ":")).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            response = build_opener(
                ProxyHandler({}), HTTPSHandler(context=self.context)
            ).open(request, timeout=self.timeout)
        except HTTPError as error:
            response = error
        except (OSError, URLError) as error:
            raise ResearchError("DSS_EGRESS_UNREACHABLE") from error
        with response:
            body = response.read(maximum + 1)
            headers = {
                str(key).lower(): str(value) for key, value in response.headers.items()
            }
            status = cast(int, response.status)
        if headers.get("x-aelev-egress-result") != "ALLOWED":
            raise ResearchError("DSS_EGRESS_REQUEST_REJECTED")
        if len(body) > maximum:
            raise ResearchError("DSS_EGRESS_RESPONSE_TOO_LARGE")
        return status, headers, cast(bytes, body)


def _document(site_url: str, url: str, status: int, body: bytes) -> Document:
    try:
        source = body.decode("utf-8", errors="replace")
    except UnicodeError as error:
        raise ResearchError("DSS_DOCUMENT_ENCODING_INVALID") from error
    projection = _HtmlProjection()
    projection.feed(source)
    links: set[str] = set()
    for candidate in projection.links:
        try:
            normalized = normalize_location_url(urljoin(url, candidate), site_url)
        except ValueError:
            continue
        if urlsplit(normalized).scheme in {"http", "https"}:
            links.add(normalized)
    rendered = html.unescape(" ".join(projection.text))[:MAX_TEXT_CHARS]
    return Document(
        url=url,
        status=status,
        content_digest=digest(body),
        text=rendered,
        links=tuple(sorted(links)[:512]),
    )


def research_site(
    client: GatewayClient,
    site_url: str,
    preferred_urls: tuple[str, ...] = (),
) -> ResearchResult:
    robots_url = urljoin(site_url, "/robots.txt")
    robots_status, _, robots_body = client.fetch(robots_url, 65_536)
    rules = RobotFileParser()
    rules.set_url(robots_url)
    if 200 <= robots_status < 300:
        rules.parse(robots_body.decode("utf-8", errors="replace").splitlines())
    else:
        rules.parse([])
    if not rules.can_fetch(USER_AGENT, site_url):
        raise ResearchError("DSS_ROBOTS_DISALLOWED")
    status, _, body = client.fetch(site_url)
    root = _document(site_url, site_url, status, body)
    candidates: list[str] = []
    seen = {site_url}
    for candidate in (*preferred_urls, *root.links):
        try:
            normalized = normalize_location_url(candidate, site_url)
        except ValueError:
            continue
        if normalized in seen or not rules.can_fetch(USER_AGENT, normalized):
            continue
        seen.add(normalized)
        candidates.append(normalized)
    documents = [root]
    for url in candidates[: MAX_PAGES - 1]:
        page_status, _, page_body = client.fetch(url)
        documents.append(_document(site_url, url, page_status, page_body))
    return ResearchResult(
        documents=tuple(documents),
        candidate_count=len(candidates),
        budget_exhausted=len(candidates) > MAX_PAGES - 1,
    )


def verify_evidence(result: dict[str, object], research: ResearchResult) -> None:
    evidence = {item.url: item.content_digest for item in research.documents}
    candidates = cast(list[dict[str, object]], result["candidates"])
    for candidate in candidates:
        points = cast(list[dict[str, object]], candidate["access_points"])
        for point in points:
            observed = evidence.get(cast(str, point["evidence_url"]))
            if observed != point["evidence_digest"]:
                raise ValueError("DSS_MODEL_EVIDENCE_NOT_OBSERVED")
