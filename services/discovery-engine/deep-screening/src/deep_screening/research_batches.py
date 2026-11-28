"""Owner-local recursive frontier and independently bounded inference batches.

The cursor contains metadata only. Resource callbacks commit immutable raw
snapshots before another resource is fetched; provider inputs never contain the
cursor. A large frontier still has O(n) owner-state and memory cost.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from . import research
from .contracts import SHA256, digest, encode, normalize_location_url
from .document_projection import MAX_ATTACHMENT, NATIVE_TYPES
from .research import (
    USER_AGENT,
    Document,
    GatewayClient,
    ResearchError,
    ResearchResult,
    project_document,
    validate_observation_time,
)
from .research_links import prioritize_observed_links

MAX_BATCH_DOCUMENTS = 8
MAX_ROBOTS_AGE_SECONDS = 86_400
REDIRECTS = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class FrontierItem:
    url: str
    depth: int


@dataclass(frozen=True)
class SourceIdentity:
    url: str
    content_digest: str
    content_type: str
    status: int


@dataclass(frozen=True)
class CachedResource:
    document: Document
    fetched_at: str


def cached_robots_fresh(resource: CachedResource, now: datetime) -> bool:
    """Share the same policy-expiry decision with durable resource storage."""
    validate_observation_time(resource.fetched_at)
    if now.tzinfo is None:
        raise ResearchError("DSS_RESEARCH_CACHE_TIME_INVALID")
    document = resource.document
    cacheable = document.status in {404, 410} or (
        200 <= document.status < 300
        and not document.truncated
        and document.headers.get("content-encoding", "identity").lower()
        in {"", "identity"}
    )
    if not cacheable:
        return False
    age = (
        now - datetime.fromisoformat(resource.fetched_at.replace("Z", "+00:00"))
    ).total_seconds()
    maximum = MAX_ROBOTS_AGE_SECONDS
    cache_control = document.headers.get("cache-control", "").lower()
    if "no-cache" in cache_control or "no-store" in cache_control:
        maximum = 0
    match = re.search(r"(?:^|,)\s*max-age\s*=\s*\"?(\d+)", cache_control)
    if match:
        maximum = min(maximum, int(match[1]))
    return 0 <= age < maximum


@dataclass(frozen=True)
class ResearchCursor:
    target_url: str
    observed_at: str
    preferred_urls: tuple[str, ...]
    frontier: tuple[FrontierItem, ...]
    seen_urls: tuple[str, ...]
    completed_urls: tuple[str, ...] = ()
    source_identities: tuple[SourceIdentity, ...] = ()
    batch_urls: tuple[str, ...] = ()
    batch_ordinal: int = 1
    total_requests: int = 0
    batch_start_requests: int = 0
    omissions: tuple[dict[str, str], ...] = ()
    observed_urls: tuple[str, ...] = ()
    schema_version: int = 1
    maximum_depth_reached: int = 0
    batch_start_omissions: int = 0

    @classmethod
    def initial(
        cls,
        target_url: str,
        preferred_urls: tuple[str, ...] = (),
        *,
        observed_at: str | None = None,
    ) -> ResearchCursor:
        target = normalize_location_url(target_url, target_url)
        preferred: list[str] = []
        for url in preferred_urls:
            try:
                value = normalize_location_url(url, target)
            except ValueError:
                continue
            if value != target and value not in preferred:
                preferred.append(value)
        return cls(
            target,
            validate_observation_time(observed_at or datetime.now(UTC).isoformat()),
            tuple(preferred),
            (FrontierItem(target, 0),),
            (target,),
        )

    def after_batch(self) -> ResearchCursor:
        """Used only by the owner's atomic completed-dispatch checkpoint."""
        return replace(
            self,
            batch_urls=(),
            batch_ordinal=self.batch_ordinal + 1,
            batch_start_requests=self.total_requests,
            batch_start_omissions=len(self.omissions),
            observed_urls=(),
        )

    def to_value(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "target_url": self.target_url,
            "observed_at": self.observed_at,
            "preferred_urls": list(self.preferred_urls),
            "frontier": [
                {"url": item.url, "depth": item.depth} for item in self.frontier
            ],
            "seen_urls": list(self.seen_urls),
            "completed_urls": list(self.completed_urls),
            "source_identities": [
                {
                    "url": item.url,
                    "content_digest": item.content_digest,
                    "content_type": item.content_type,
                    "status": item.status,
                }
                for item in self.source_identities
            ],
            "batch_urls": list(self.batch_urls),
            "batch_ordinal": self.batch_ordinal,
            "total_requests": self.total_requests,
            "batch_start_requests": self.batch_start_requests,
            "omissions": [dict(item) for item in self.omissions],
            "observed_urls": list(self.observed_urls),
            "maximum_depth_reached": self.maximum_depth_reached,
            "batch_start_omissions": self.batch_start_omissions,
        }

    @classmethod
    def from_value(cls, value: object) -> ResearchCursor:
        invalid = "DSS_RESEARCH_CURSOR_INVALID"
        fields = {
            "schema_version",
            "target_url",
            "observed_at",
            "preferred_urls",
            "frontier",
            "seen_urls",
            "completed_urls",
            "source_identities",
            "batch_urls",
            "batch_ordinal",
            "total_requests",
            "batch_start_requests",
            "omissions",
            "observed_urls",
            "maximum_depth_reached",
            "batch_start_omissions",
        }
        if not isinstance(value, dict):
            raise ResearchError(invalid)
        raw = cast(dict[str, object], value)
        if set(raw) != fields:
            raise ResearchError(invalid)
        target, observed = raw["target_url"], raw["observed_at"]
        if not isinstance(target, str) or not isinstance(observed, str):
            raise ResearchError(invalid)
        try:
            if normalize_location_url(target, target) != target:
                raise ValueError(invalid)
            validate_observation_time(observed)
        except (ValueError, ResearchError) as error:
            raise ResearchError(invalid) from error

        def integer(name: str, minimum: int) -> int:
            item = raw[name]
            if type(item) is not int or item < minimum:
                raise ResearchError(invalid)
            return item

        def urls(name: str) -> tuple[str, ...]:
            items = raw[name]
            if not isinstance(items, list):
                raise ResearchError(invalid)
            result: list[str] = []
            unique: set[str] = set()
            for item in cast(list[object], items):
                if not isinstance(item, str):
                    raise ResearchError(invalid)
                try:
                    if normalize_location_url(item, target) != item:
                        raise ValueError(invalid)
                except ValueError as error:
                    raise ResearchError(invalid) from error
                if item in unique:
                    raise ResearchError(invalid)
                unique.add(item)
                result.append(item)
            return tuple(result)

        if integer("schema_version", 1) != 1:
            raise ResearchError(invalid)
        ordinal = integer("batch_ordinal", 1)
        requests = integer("total_requests", 0)
        start = integer("batch_start_requests", 0)
        maximum_depth = integer("maximum_depth_reached", 0)
        start_omissions = integer("batch_start_omissions", 0)
        if start > requests:
            raise ResearchError(invalid)
        seen, completed, batch = (
            urls("seen_urls"),
            urls("completed_urls"),
            urls("batch_urls"),
        )
        if len(batch) > MAX_BATCH_DOCUMENTS or not set(batch).issubset(completed):
            raise ResearchError(invalid)
        if not set(completed).issubset(seen):
            raise ResearchError(invalid)
        frontier: list[FrontierItem] = []
        raw_frontier = raw["frontier"]
        if not isinstance(raw_frontier, list):
            raise ResearchError(invalid)
        for item in cast(list[object], raw_frontier):
            if not isinstance(item, dict):
                raise ResearchError(invalid)
            entry = cast(dict[str, object], item)
            if set(entry) != {"url", "depth"}:
                raise ResearchError(invalid)
            url, depth = entry["url"], entry["depth"]
            if not isinstance(url, str) or type(depth) is not int or depth < 0:
                raise ResearchError(invalid)
            if (
                url not in seen
                or url in completed
                or any(i.url == url for i in frontier)
            ):
                raise ResearchError(invalid)
            frontier.append(FrontierItem(url, depth))
        identities: list[SourceIdentity] = []
        sources = raw["source_identities"]
        if not isinstance(sources, list):
            raise ResearchError(invalid)
        for item in cast(list[object], sources):
            if not isinstance(item, dict):
                raise ResearchError(invalid)
            source = cast(dict[str, object], item)
            if set(source) != {
                "url",
                "content_digest",
                "content_type",
                "status",
            }:
                raise ResearchError(invalid)
            url, sha, mime, status = (
                source[k] for k in ("url", "content_digest", "content_type", "status")
            )
            if (
                not isinstance(url, str)
                or url not in completed
                or any(i.url == url for i in identities)
                or not isinstance(sha, str)
                or not SHA256.fullmatch(sha)
                or not isinstance(mime, str)
                or not mime
                or type(status) is not int
                or not 100 <= status <= 599
            ):
                raise ResearchError(invalid)
            identities.append(SourceIdentity(url, sha, mime, status))
        if {i.url for i in identities} != set(completed):
            raise ResearchError(invalid)
        raw_omissions = raw["omissions"]
        if not isinstance(raw_omissions, list):
            raise ResearchError(invalid)
        omissions: list[dict[str, str]] = []
        for item in cast(list[object], raw_omissions):
            if not isinstance(item, dict):
                raise ResearchError(invalid)
            omission = cast(dict[str, object], item)
            if set(omission) != {"url", "reason"}:
                raise ResearchError(invalid)
            if any(
                not isinstance(omission[k], str) or not omission[k] for k in omission
            ):
                raise ResearchError(invalid)
            omissions.append(cast(dict[str, str], dict(omission)))
        if start_omissions > len(omissions):
            raise ResearchError(invalid)
        return cls(
            target,
            observed,
            urls("preferred_urls"),
            tuple(frontier),
            seen,
            completed,
            tuple(identities),
            batch,
            ordinal,
            requests,
            start,
            tuple(omissions),
            urls("observed_urls"),
            maximum_depth_reached=maximum_depth,
            batch_start_omissions=start_omissions,
        )


def new_cursor(
    target_url: str,
    preferred_urls: tuple[str, ...] = (),
    *,
    observed_at: str | None = None,
) -> ResearchCursor:
    return ResearchCursor.initial(target_url, preferred_urls, observed_at=observed_at)


@dataclass(frozen=True)
class ResearchBatch:
    research: ResearchResult
    cursor: ResearchCursor
    exhausted: bool


LoadResource = Callable[[str, str], CachedResource | None]
RecordResource = Callable[[str, Document, str, ResearchCursor], Document]
SaveCursor = Callable[[ResearchCursor], None]


class _Collector:
    def __init__(
        self,
        client: GatewayClient,
        cursor: ResearchCursor,
        load_resource: LoadResource,
        record_resource: RecordResource,
        save_cursor: SaveCursor,
        now: Callable[[], datetime],
        context: dict[str, object],
        operator: dict[str, object] | None,
    ) -> None:
        self.client, self.cursor = client, ResearchCursor.from_value(cursor.to_value())
        self.load, self.record, self.save_callback = (
            load_resource,
            record_resource,
            save_cursor,
        )
        self.now, self.context, self.operator = now, context, operator

    def save(self, cursor: ResearchCursor) -> None:
        self.save_callback(cursor)
        self.cursor = cursor

    def validate_cached(
        self, resource: CachedResource, url: str, maximum: int = MAX_ATTACHMENT
    ) -> Document:
        document = resource.document
        if (
            document.url != url
            or document.content_digest != digest(document.body)
            or len(document.body) > maximum
        ):
            raise ResearchError("DSS_RESEARCH_CACHE_INVALID")
        validate_observation_time(resource.fetched_at)
        return document

    def fetch_resource(self, kind: str, url: str, depth: int) -> Document:
        maximum = 65_536 if kind == "ROBOTS" else MAX_ATTACHMENT
        cached = self.load(kind, url)
        if cached is not None:
            document = self.validate_cached(cached, url, maximum)
            if kind == "DOCUMENT" or cached_robots_fresh(cached, self.now()):
                return document
        status, headers, body = self.client.fetch(url, maximum)
        if len(body) > maximum:
            raise ResearchError("DSS_EGRESS_RESPONSE_TOO_LARGE")
        headers = {k.lower(): v for k, v in headers.items()}
        document = project_document(
            self.cursor.target_url, url, status, headers, body, depth, maximum
        )
        observed = self.cursor.observed_urls
        if kind == "DOCUMENT" and url not in observed:
            observed += (url,)
        cursor = replace(
            self.cursor,
            total_requests=self.cursor.total_requests + 1,
            observed_urls=observed,
            maximum_depth_reached=(
                max(self.cursor.maximum_depth_reached, depth)
                if kind == "DOCUMENT"
                else self.cursor.maximum_depth_reached
            ),
        )
        stamp = self.now().isoformat()
        saved = self.record(kind, document, stamp, cursor)
        if (
            saved.url,
            saved.body,
            saved.content_digest,
            saved.status,
            saved.projection(),
        ) != (
            document.url,
            document.body,
            document.content_digest,
            document.status,
            document.projection(),
        ):
            raise ResearchError("DSS_RESEARCH_CACHE_INVALID")
        self.cursor = cursor
        return saved

    def fetch(
        self, url: str, depth: int, kind: str, rules: RobotFileParser | None = None
    ) -> Document:
        parts = urlsplit(self.cursor.target_url)
        boundary = (
            f"{parts.scheme}://{parts.netloc}/"
            if kind == "ROBOTS"
            else self.cursor.target_url
        )
        visited: set[str] = set()
        for _ in range(3):
            if url in visited:
                raise ResearchError("DSS_RESEARCH_REDIRECT_LOOP")
            if rules is not None and not rules.can_fetch(USER_AGENT, url):
                raise ResearchError("DSS_ROBOTS_DISALLOWED")
            visited.add(url)
            document = self.fetch_resource(kind, url, depth)
            if document.status not in REDIRECTS:
                return document
            try:
                url = normalize_location_url(
                    urljoin(url, document.headers.get("location", "")), boundary
                )
            except ValueError:
                raise ResearchError("DSS_REDIRECT_OUTSIDE_TARGET") from None
        raise ResearchError("DSS_RESEARCH_REDIRECT_LIMIT")

    def robots(self) -> RobotFileParser:
        document = self.fetch(
            urljoin(self.cursor.target_url, "/robots.txt"), 0, "ROBOTS"
        )
        if document.status not in {404, 410} and (
            document.truncated
            or document.status >= 500
            or document.status in {401, 403, 429}
            or document.headers.get("content-encoding", "identity").lower()
            not in {"", "identity"}
        ):
            raise ResearchError("DSS_ROBOTS_UNAVAILABLE")
        rules = RobotFileParser()
        rules.set_url(document.url)
        rules.parse(
            document.body.decode("utf-8", errors="replace").splitlines()
            if 200 <= document.status < 300
            else []
        )
        return rules

    def documents(self) -> tuple[Document, ...]:
        result: list[Document] = []
        for url in self.cursor.batch_urls:
            cached = self.load("DOCUMENT", url)
            if cached is None:
                raise ResearchError("DSS_RESEARCH_CACHE_MISSING")
            document = self.validate_cached(cached, url)
            self.check_identity(document)
            result.append(document)
        return tuple(result)

    def check_identity(self, document: Document) -> None:
        old = next(
            (
                item
                for item in self.cursor.source_identities
                if item.url == document.url
            ),
            None,
        )
        if old is not None and (old.content_digest, old.content_type, old.status) != (
            document.content_digest,
            document.content_type,
            document.status,
        ):
            raise ResearchError("DSS_SOURCE_CHANGED_DURING_RESEARCH")

    def result(
        self, documents: tuple[Document, ...], exhausted: bool
    ) -> ResearchResult:
        # Full omission history remains in owner state and immutable resources;
        # only a bounded diagnostic projection is part of each inference input.
        local_omissions = self.cursor.omissions[self.cursor.batch_start_omissions :]
        omissions = local_omissions[:8]
        if len(local_omissions) > len(omissions):
            omissions += (
                {
                    "url": self.cursor.target_url,
                    "reason": "ADDITIONAL_OMISSIONS_RECORDED",
                },
            )
        if not exhausted and self.cursor.frontier:
            omissions += (
                {"url": self.cursor.frontier[0].url, "reason": "FRONTIER_REMAINS"},
            )
        return ResearchResult(
            documents,
            max(0, len(self.cursor.seen_urls) - 1),
            not exhausted or bool(local_omissions),
            omissions,
            self.cursor.total_requests - self.cursor.batch_start_requests,
            self.cursor.observed_urls,
            self.cursor.observed_at,
            cast(dict[str, object] | None, self.context["subject_snapshot"]),
            cast(dict[str, object] | None, self.context["quality_feedback"]),
            cast(str | None, self.context["semantic_profile"]),
            batch_ordinal=self.cursor.batch_ordinal,
            frontier_remaining=len(self.cursor.frontier),
            frontier_exhausted=exhausted,
            total_requests=self.cursor.total_requests,
            omission_count=len(local_omissions),
        )

    def fits(self, documents: tuple[Document, ...], document: Document) -> bool:
        if len(documents) >= MAX_BATCH_DOCUMENTS:
            return False
        total = sum(
            len(d.body)
            for d in (*documents, document)
            if d.content_type in NATIVE_TYPES
        )
        return (
            total <= MAX_ATTACHMENT
            and len(
                encode(
                    self.result((*documents, document), False).input_value(
                        self.cursor.target_url, self.operator
                    )
                )
            )
            <= research.MAX_MODEL_INPUT
        )

    def consume(self, entry: FrontierItem, document: Document | None) -> None:
        frontier = [
            item
            for item in self.cursor.frontier[1:]
            if document is None or item.url != document.url
        ]
        seen = list(self.cursor.seen_urls)
        completed = self.cursor.completed_urls
        identities = self.cursor.source_identities
        omissions = self.cursor.omissions
        batch = self.cursor.batch_urls
        if document is None:
            omissions += ({"url": entry.url, "reason": "ROBOTS_DISALLOWED"},)
        else:
            self.check_identity(document)
            if document.url not in completed:
                completed += (document.url,)
                identities += (
                    SourceIdentity(
                        document.url,
                        document.content_digest,
                        document.content_type,
                        document.status,
                    ),
                )
                if document.url not in seen:
                    seen.append(document.url)
                for reason, present in (
                    (document.blocker, bool(document.blocker)),
                    ("SOURCE_TRUNCATED", document.truncated),
                    ("PROJECTION_LIMITED", document.projection_limited),
                ):
                    if present:
                        omissions += (
                            {"url": document.url, "reason": cast(str, reason)},
                        )
                if document.usable:
                    batch += (document.url,)
                    links = prioritize_observed_links(
                        document.links,
                        document_url=document.url,
                        target_url=self.cursor.target_url,
                        content_type=document.content_type,
                        body=document.body,
                        header=document.headers.get(
                            "content-type", document.content_type
                        ),
                    )
                    preferred = self.cursor.preferred_urls if entry.depth == 0 else ()
                    for url in (*preferred, *links):
                        try:
                            normalized = normalize_location_url(
                                url, self.cursor.target_url
                            )
                        except ValueError:
                            continue
                        if normalized not in seen:
                            seen.append(normalized)
                            frontier.append(FrontierItem(normalized, entry.depth + 1))
        self.save(
            replace(
                self.cursor,
                frontier=tuple(frontier),
                seen_urls=tuple(seen),
                completed_urls=completed,
                source_identities=identities,
                batch_urls=batch,
                omissions=omissions,
            )
        )

    def collect(self) -> ResearchBatch:
        if (
            len(
                encode(
                    self.result((), not self.cursor.frontier).input_value(
                        self.cursor.target_url, self.operator
                    )
                )
            )
            > research.MAX_MODEL_INPUT
        ):
            raise ResearchError("DSS_MODEL_INPUT_BUDGET_EXCEEDED")
        documents = self.documents()
        while self.cursor.frontier:
            entry = self.cursor.frontier[0]
            rules = self.robots()
            if not rules.can_fetch(USER_AGENT, entry.url):
                self.consume(entry, None)
                continue
            document = self.fetch(entry.url, entry.depth, "DOCUMENT", rules)
            self.check_identity(document)
            if document.url in self.cursor.completed_urls:
                self.consume(entry, document)
                continue
            if document.usable and not self.fits(documents, document):
                if not documents:
                    raise ResearchError("DSS_RESEARCH_DOCUMENT_INPUT_BUDGET_EXCEEDED")
                return ResearchBatch(self.result(documents, False), self.cursor, False)
            self.consume(entry, document)
            if document.usable:
                documents += (document,)
        return ResearchBatch(self.result(documents, True), self.cursor, True)


def collect_next_batch(
    client: GatewayClient,
    cursor: ResearchCursor,
    *,
    load_resource: LoadResource,
    record_resource: RecordResource,
    save_cursor: SaveCursor,
    subject_snapshot: dict[str, object] | None = None,
    quality_feedback: dict[str, object] | None = None,
    operator_selection: dict[str, object] | None = None,
    semantic_profile: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> ResearchBatch:
    return _Collector(
        client,
        cursor,
        load_resource,
        record_resource,
        save_cursor,
        now or (lambda: datetime.now(UTC)),
        {
            "subject_snapshot": subject_snapshot,
            "quality_feedback": quality_feedback,
            "semantic_profile": semantic_profile,
        },
        operator_selection,
    ).collect()
