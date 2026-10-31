"""Bounded, owner-local two-round material collection; never a site verdict."""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from .site_links import MAX_CANDIDATES, RULE, Anchor, Frontier, service_link

MAX_REQUESTS = 8
MAX_BYTES = 131_072
MAX_CHARACTERS = 4_000
SHINGLE_WORDS = 9
IGNORED = frozenset(
    {
        "script",
        "style",
        "svg",
        "noscript",
        "template",
        "nav",
        "header",
        "footer",
        "form",
    }
)
BLOCKS = frozenset({"p", "div", "li", "section", "article", "main", "h1", "h2", "h3"})
ASSETS = re.compile(r"\.(?:pdf|zip|png|jpg|jpeg|gif|svg|css|js|xml|ico)$", re.I)
HIDDEN_LINKS = frozenset({"script", "style", "template", "svg", "noscript"})
VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


class CollectionError(ValueError):
    """A technical failure must not become a thematic negative."""


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def page_url(value: str) -> str:
    """Canonicalize a bounded fetch key, not the service's domain site_id."""
    if any(ord(char) < 33 for char in value) or "\\" in value:
        raise CollectionError("INVALID_URL")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 80, 443}
        or parsed.query
    ):
        raise CollectionError("UNSUPPORTED_URL")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    forbidden_host = host.rstrip(".")
    if forbidden_host == "localhost" or forbidden_host.endswith(
        (".localhost", ".local", ".internal", ".test")
    ):
        raise CollectionError("NONPUBLIC_URL")
    try:
        address = ipaddress.ip_address(forbidden_host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise CollectionError("NONPUBLIC_URL")
    authority = host
    if ":" in host:
        authority = "[" + host + "]"
    default_port = 80 if parsed.scheme == "http" else 443
    if parsed.port not in {None, default_port}:
        authority += ":" + str(parsed.port)
    return urlunsplit((parsed.scheme, authority, parsed.path or "/", "", ""))


def origin(value: str) -> str:
    parsed = urlsplit(page_url(value))
    return urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


class Document(HTMLParser):
    """Collect observed anchors and visible blocks, excluding common boilerplate."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.anchors: list[Anchor] = []
        self.anchor: tuple[str, str, str, list[str]] | None = None
        self.regions: list[tuple[str, str]] = []
        self.blocks: list[str] = []
        self.parts: list[str] = []
        self.ignored: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        role = (attributes.get("role") or "").casefold()
        region = None
        if tag in {"main", "article"} or role == "main":
            region = "CONTENT"
        elif tag == "footer" or role == "contentinfo":
            region = "FOOTER"
        elif tag in {"nav", "header"} or role in {"navigation", "banner"}:
            region = "NAVIGATION"
        if tag not in VOID_TAGS:
            self.regions.append(
                (tag, region or (self.regions[-1][1] if self.regions else "BODY"))
            )
        if tag == "a" and not HIDDEN_LINKS.intersection(self.ignored):
            self.finish_anchor()
            href = attributes.get("href")
            if href and len(self.links) < 256:
                self.links.append(href)
                self.anchor = (
                    href,
                    self.regions[-1][1] if self.regions else "BODY",
                    attributes.get("aria-label") or attributes.get("title") or "",
                    [],
                )
        if tag in IGNORED:
            self.flush()
            self.ignored.append(tag)
        elif tag in BLOCKS and not self.ignored:
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self.finish_anchor()
        for index in range(len(self.regions) - 1, -1, -1):
            if self.regions[index][0] == tag:
                del self.regions[index:]
                break
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag in BLOCKS:
            self.flush()

    def handle_data(self, data: str) -> None:
        if self.anchor is not None and not HIDDEN_LINKS.intersection(self.ignored):
            self.anchor[3].append(data)
        if not self.ignored:
            self.parts.append(data)

    def finish_anchor(self) -> None:
        if self.anchor is not None:
            href, region, fallback, parts = self.anchor
            label = " ".join(" ".join(parts).split()) or fallback
            self.anchors.append(Anchor(href, label, region))
            self.anchor = None

    def flush(self) -> None:
        value = " ".join(" ".join(self.parts).split())
        if value:
            self.blocks.append(value)
        self.parts.clear()


def shingles(value: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", normalize(value))
    return {
        tuple(words[index : index + SHINGLE_WORDS])
        for index in range(len(words) - SHINGLE_WORDS + 1)
    }


def novel_text(
    blocks: list[str], existing: list[str], *, character_limit: int = MAX_CHARACTERS
) -> str:
    """Remove exact blocks and already sampled nine-word runs before the cap."""
    known = {item for value in existing for item in shingles(value)}
    previous = [normalize(value) for value in existing]
    pieces: list[str] = []
    for block in blocks:
        if any(normalize(block) in value for value in previous):
            continue
        matches = list(re.finditer(r"\w+", block))
        words = [normalize(match.group()) for match in matches]
        repeated: set[int] = set()
        for index in range(len(words) - SHINGLE_WORDS + 1):
            if tuple(words[index : index + SHINGLE_WORDS]) in known:
                repeated.update(range(index, index + SHINGLE_WORDS))
        start = 0
        for index in range(len(matches) + 1):
            if index < len(matches) and index not in repeated:
                continue
            if index > start:
                end = matches[index].start() if index < len(matches) else len(block)
                piece = block[matches[start].start() : end].strip()
                if len(piece) >= 60:
                    pieces.append(piece)
                    known.update(shingles(piece))
                    previous.append(normalize(piece))
            start = index + 1
    return "\n".join(pieces)[:character_limit].strip()


def expand(
    case: dict[str, Any],
    fetch: Callable[[str], Response],
    *,
    additional_characters: int | None = None,
) -> dict[str, Any]:
    """Preserve the seed; collect by total text budget or historical two rounds."""
    if case.get("kind") != "OWN_QUEUE_UNLABELED" or len(case["documents"]) != 1:
        raise CollectionError("OWN_SINGLE_PAGE_INPUT_REQUIRED")
    if additional_characters is not None:
        if additional_characters != MAX_CHARACTERS:
            raise CollectionError("UNSUPPORTED_TEXT_BUDGET")
        if len(case["documents"][0]["text"]) > MAX_CHARACTERS:
            raise CollectionError("BASE_TEXT_BUDGET_EXCEEDED")
    result = copy.deepcopy(case)
    documents = result["documents"]
    scope = origin(case["site_url"])
    visited = {page_url(document["url"]) for document in documents}
    if any(origin(value) != scope for value in visited):
        raise CollectionError("SEED_ORIGIN_MISMATCH")
    frontier = Frontier()
    attempts: list[dict[str, Any]] = []
    requests = 0

    def read(
        url: str, selection: dict[str, str | int | bool]
    ) -> tuple[str, Document] | None:
        nonlocal requests
        for _ in range(4):
            if requests >= MAX_REQUESTS:
                return None
            requests += 1
            response = fetch(url)
            attempts.append({"url": url, "status": response.status, **selection})
            if len(response.body) > MAX_BYTES:
                raise CollectionError("RESPONSE_TOO_LARGE")
            if 300 <= response.status < 400:
                try:
                    next_url = page_url(
                        urljoin(url, response.headers.get("location", ""))
                    )
                except ValueError:
                    attempts[-1]["skipped"] = "INVALID_REDIRECT_TARGET"
                    return None
                if origin(next_url) != scope or next_url in visited:
                    attempts[-1]["skipped"] = "REDIRECT_OUTSIDE_SCOPE_OR_REPEATED"
                    return None
                if service_link(next_url, ""):
                    attempts[-1]["skipped"] = "SERVICE_REDIRECT_TARGET"
                    return None
                visited.add(next_url)
                url = next_url
                continue
            if not 200 <= response.status < 300:
                attempts[-1]["skipped"] = "UPSTREAM_HTTP_STATUS"
                return None
            if response.headers.get("content-type", "").split(";", 1)[
                0
            ].strip() not in {
                "text/html",
                "application/xhtml+xml",
            }:
                attempts[-1]["skipped"] = "NOT_HTML"
                return None
            parser = Document()
            charset = re.search(
                r"charset=[\"']?([\w-]+)",
                response.headers.get("content-type", ""),
                re.I,
            )
            try:
                parser.feed(
                    response.body.decode(
                        charset[1] if charset else "utf-8", errors="replace"
                    )
                )
            except LookupError as error:
                raise CollectionError("UNSUPPORTED_CHARSET") from error
            parser.flush()
            parser.finish_anchor()
            return url, parser
        return None

    def discover(url: str, parser: Document, depth: int, *, descend: bool) -> None:
        for anchor in parser.anchors:
            try:
                target = page_url(urljoin(url, anchor.href))
            except ValueError:
                continue
            if (
                origin(target) == scope
                and target not in visited
                and not ASSETS.search(urlsplit(target).path)
            ):
                frontier.offer(target, anchor, url, depth, descend=descend)

    # The old handoff has no HTML/links. This read supplies navigation only;
    # its text never replaces or repeats the immutable Base sample.
    visited.add(scope)
    root = read(scope, {"selection_reason": "ROOT_NAVIGATION"})
    if root is not None:
        discover(*root, 1, descend=False)
    remaining = additional_characters
    rounds = range(1, MAX_REQUESTS) if remaining is not None else (1, 2)
    for round_number in rounds:
        if remaining is not None and remaining < 120:
            break
        while frontier.pending and requests < MAX_REQUESTS:
            candidate = frontier.take()
            url = candidate.url
            if url in visited:
                continue
            visited.add(url)
            page = read(url, candidate.evidence())
            if page is None:
                continue
            final_url, parser = page
            text = novel_text(
                parser.blocks,
                [document["text"] for document in documents],
                character_limit=remaining if remaining is not None else MAX_CHARACTERS,
            )
            discover(final_url, parser, candidate.depth + 1, descend=len(text) < 120)
            if len(text) < 120:
                attempts[-1]["skipped"] = "INSUFFICIENT_NOVEL_TEXT"
                continue
            documents.append({"url": final_url, "text": text})
            attempts[-1]["added_in_round"] = round_number
            if remaining is not None:
                remaining -= len(text)
            break
    result["coverage"] = "SAVED_INPUT_ONLY"
    result["collection"] = {
        "flow": "BASE_PLUS_TWO_DISTINCT_PAGES_V1",
        "seed_sha256": hashlib.sha256(
            case["documents"][0]["text"].encode()
        ).hexdigest(),
        "requested_additions": 2,
        "added_pages": len(documents) - 1,
        "complete_two_rounds": len(documents) == 3,
        "full_site_coverage": False,
        "requests": requests,
        "link_selection": {
            "rule": RULE,
            "candidate_limit": MAX_CANDIDATES,
            "excluded_service_links": frontier.excluded_service_links,
        },
        "attempts": attempts,
        "documents": [
            {
                "url": document["url"],
                "text_sha256": hashlib.sha256(document["text"].encode()).hexdigest(),
                "source": "BASE_HANDOFF" if index == 0 else "ADVANCE_COLLECTION",
            }
            for index, document in enumerate(documents)
        ],
    }
    if additional_characters is not None:
        collection = result["collection"]
        collection.pop("requested_additions")
        collection.pop("complete_two_rounds")
        collection.update(
            {
                "flow": "BASE_PLUS_EQUAL_PLAIN_TEXT_BUDGET_V2",
                "base_text_limit": MAX_CHARACTERS,
                "additional_text_limit": additional_characters,
                "added_characters": sum(len(d["text"]) for d in documents[1:]),
                "budget_filled": remaining == 0,
                "extraction": "HTML_TO_PLAIN_TEXT_NO_SCRIPT_EXECUTION",
            }
        )
    return result
