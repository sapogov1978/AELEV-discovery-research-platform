from __future__ import annotations

import base64
import gzip
import hashlib
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol, cast
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import httpx
from opentelemetry import trace
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from base_screening.document_text import HtmlTextParser as _HtmlText
from base_screening.document_text import (
    decode_document,
    detect_search_text_language,
    normalize_search_text,
    response_text_metadata,
)
from base_screening.egress import GatewayConnection, IdentityRevision
from base_screening.handoff import ScreeningHandoffBuilder
from base_screening.languages import (
    canonical_language,
    canonical_languages,
    language_context,
)
from base_screening.observability import measured_stage
from base_screening.page_disposition import detect_page_disposition
from base_screening.policy import (
    ExplorationPolicy,
    ExtractedFeatures,
    PolicyDecision,
    content_age_years,
    evaluate_policy,
    semantic_profile_from_definition,
)
from base_screening.repository import (
    FrontierLease,
    RedirectHop,
    Repository,
    TriageResult,
)
from base_screening.screening_evidence import ScreeningEvidence
from base_screening.screening_profile import (
    ScreeningProfile as SemanticSubjectProfile,
)
from base_screening.screening_profile import (
    build_screening_profile,
    matched_literal_terms,
)
from base_screening.skip_rechecks import (
    next_skip_recheck_stage,
    skip_recheck_seconds,
)
from base_screening.urls import normalize_public_url

TRACER = trace.get_tracer(__name__)
_ROBOTS_CACHE: ContextVar[dict[str, robotparser.RobotFileParser | None] | None] = (
    ContextVar("crawler_robots_attempt_cache", default=None)
)


@contextmanager
def research_attempt() -> Generator[None]:
    """Reuse complete robots rules only inside one bounded research attempt."""
    token = _ROBOTS_CACHE.set({})
    try:
        yield
    finally:
        _ROBOTS_CACHE.reset(token)


class GatewayError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PermanentFetchError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Snapshot:
    content: bytes
    content_type: str
    final_url: str
    truncated: bool
    declared_charset: str | None = None
    content_languages: tuple[str, ...] = ()
    redirect_chain: tuple[RedirectHop, ...] = ()


class SnapshotFetcher(Protocol):
    def fetch(self, root_url: str) -> Snapshot: ...


def close_snapshot_fetcher(fetcher: SnapshotFetcher | None) -> None:
    close = getattr(fetcher, "close", None)
    if callable(close):
        close()


class GatewayFetcher:
    def __init__(
        self,
        gateway: GatewayConnection | str,
        *,
        timeout_seconds: float,
        max_bytes: int,
        robots_max_bytes: int,
        user_agent: str,
        max_redirects: int = 5,
    ) -> None:
        gateway_url = gateway.url if isinstance(gateway, GatewayConnection) else gateway
        parsed = urlsplit(gateway_url)
        if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
            raise ValueError("exploration gateway URL is invalid")
        if timeout_seconds <= 0 or max_bytes < 1 or robots_max_bytes < 1:
            raise ValueError("base-screening limits must be positive")
        if not 0 <= max_redirects <= 20:
            raise ValueError("base-screening redirect limit must be between 0 and 20")
        self._gateway_url = gateway_url.rstrip("/")
        self._connection = gateway if isinstance(gateway, GatewayConnection) else None
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes
        self._robots_max_bytes = robots_max_bytes
        self._user_agent = user_agent
        self._max_redirects = max_redirects
        self._client: httpx.Client | None = None
        self._client_identity: IdentityRevision | None = None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        self._client_identity = None

    def _gateway_client(self) -> httpx.Client:
        if self._connection is not None:
            try:
                revision = self._connection.identity_revision()
                if self._client is None or revision != self._client_identity:
                    candidate = self._connection.client()
                    try:
                        confirmed = self._connection.identity_revision()
                    except OSError:
                        candidate.close()
                        raise
                    if confirmed != revision:
                        candidate.close()
                        raise GatewayError("EGRESS_GATEWAY_UNAVAILABLE")
                    previous = self._client
                    self._client, self._client_identity = candidate, confirmed
                    if previous is not None:
                        previous.close()
            except (OSError, ValueError, httpx.HTTPError):
                # Identity failures belong to gateway readiness, never site SKIP.
                raise GatewayError("EGRESS_GATEWAY_UNAVAILABLE") from None
        elif self._client is None:
            self._client = httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                limits=httpx.Limits(
                    max_connections=4,
                    max_keepalive_connections=2,
                    keepalive_expiry=30,
                ),
            )
        assert self._client is not None
        return self._client

    def fetch(self, root_url: str) -> Snapshot:
        last_error: Exception = RuntimeError("NO_HTTP_ENDPOINT")
        parsed = urlsplit(root_url)
        suffix = parsed.path or "/"
        if parsed.query:
            suffix += "?" + parsed.query
        for scheme in ("https", "http"):
            initial_url = f"{scheme}://{parsed.netloc}{suffix}"
            try:
                response, final_url, redirect_chain = self._fetch_document(initial_url)
                response.raise_for_status()
                content_type, charset, languages = response_text_metadata(
                    response.headers.get("content-type", ""),
                    response.headers.get("content-language", ""),
                )
                return Snapshot(
                    content=response.content,
                    content_type=content_type,
                    final_url=final_url,
                    truncated=_response_is_truncated(response, self._max_bytes),
                    declared_charset=charset,
                    content_languages=languages,
                    redirect_chain=redirect_chain,
                )
            except PermanentFetchError:
                raise
            except Exception as error:
                last_error = error
        raise last_error

    def _fetch_document(
        self, initial_url: str
    ) -> tuple[httpx.Response, str, tuple[RedirectHop, ...]]:
        current_url = initial_url
        visited: set[str] = set()
        redirect_chain: list[RedirectHop] = []
        for hop in range(self._max_redirects + 1):
            if current_url in visited:
                raise PermanentFetchError("REDIRECT_LOOP")
            visited.add(current_url)
            self._check_robots(current_url)
            response = self._fetch_through_gateway(current_url, self._max_bytes)
            if 300 <= response.status_code < 400:
                if hop == self._max_redirects:
                    raise PermanentFetchError("REDIRECT_LIMIT_EXCEEDED")
                target_url = self._redirect_target(
                    current_url,
                    response,
                    invalid_code="REDIRECT_LOCATION_INVALID",
                )
                redirect_chain.append(
                    RedirectHop(
                        source_url=current_url,
                        target_url=target_url,
                        mechanism="HTTP",
                        status_code=response.status_code,
                    )
                )
                current_url = target_url
                continue
            client_redirect = _client_redirect_target(response, current_url)
            if client_redirect is None:
                return response, current_url, tuple(redirect_chain)
            if hop == self._max_redirects:
                raise PermanentFetchError("REDIRECT_LIMIT_EXCEEDED")
            target_url, mechanism = client_redirect
            redirect_chain.append(
                RedirectHop(
                    source_url=current_url,
                    target_url=target_url,
                    mechanism=mechanism,
                    status_code=None,
                )
            )
            current_url = target_url
        raise AssertionError("redirect loop must terminate")

    @measured_stage("fetch.robots")
    def _check_robots(self, url: str) -> None:
        parsed = urlsplit(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        cache = _ROBOTS_CACHE.get()
        if cache is not None and robots_url in cache:
            rules = cache[robots_url]
            if rules is not None and not rules.can_fetch(self._user_agent, url):
                raise PermanentFetchError("ROBOTS_DISALLOWED")
            return
        response, _ = self._fetch_redirect_chain(
            robots_url,
            self._robots_max_bytes,
            invalid_code="ROBOTS_REDIRECT_LOCATION_INVALID",
            loop_code="ROBOTS_REDIRECT_LOOP",
            limit_code="ROBOTS_REDIRECT_LIMIT_EXCEEDED",
        )
        if response.status_code in {404, 410}:
            if cache is not None:
                cache[robots_url] = None
            return
        response.raise_for_status()
        if _response_is_truncated(response, self._robots_max_bytes):
            raise PermanentFetchError("ROBOTS_INCOMPLETE")
        rules = robotparser.RobotFileParser()
        rules.set_url(robots_url)
        rules.parse(response.content.decode("utf-8", errors="replace").splitlines())
        if cache is not None:
            cache[robots_url] = rules
        if not rules.can_fetch(self._user_agent, url):
            raise PermanentFetchError("ROBOTS_DISALLOWED")

    def _fetch_redirect_chain(
        self,
        initial_url: str,
        max_bytes: int,
        *,
        invalid_code: str,
        loop_code: str,
        limit_code: str,
    ) -> tuple[httpx.Response, str]:
        current_url = initial_url
        visited: set[str] = set()
        for hop in range(self._max_redirects + 1):
            if current_url in visited:
                raise PermanentFetchError(loop_code)
            visited.add(current_url)
            response = self._fetch_through_gateway(current_url, max_bytes)
            if not 300 <= response.status_code < 400:
                return response, current_url
            if hop == self._max_redirects:
                raise PermanentFetchError(limit_code)
            current_url = self._redirect_target(
                current_url,
                response,
                invalid_code=invalid_code,
            )
        raise AssertionError("redirect loop must terminate")

    @staticmethod
    def _redirect_target(
        current_url: str,
        response: httpx.Response,
        *,
        invalid_code: str,
    ) -> str:
        location = response.headers.get("location", "").strip()
        normalized = normalize_public_url(urljoin(current_url, location))
        if normalized is None:
            raise PermanentFetchError(invalid_code)
        return normalized

    @measured_stage("fetch.gateway")
    def _fetch_through_gateway(self, url: str, max_bytes: int) -> httpx.Response:
        document = {
            "method": "GET",
            "url": url,
            "headers": {
                "accept": "text/html,application/xhtml+xml,application/json;q=0.9",
                "range": f"bytes=0-{max_bytes - 1}",
                "user-agent": self._user_agent,
            },
            "body": base64.b64encode(b"").decode("ascii"),
            "max_bytes": max_bytes,
            "truncate": True,
        }
        from base_screening.health_heartbeat import operation

        with operation("http"):
            response = self._gateway_client().post(
                self._gateway_url + "/v1/fetch", json=document
            )
        if response.headers.get("x-aelev-egress-result") != "ALLOWED":
            code = "EGRESS_GATEWAY_UNAVAILABLE"
            try:
                value = cast(object, response.json())
                if isinstance(value, dict):
                    candidate = cast(dict[str, object], value).get("code")
                    if isinstance(candidate, str):
                        code = candidate
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            raise GatewayError(code)
        return response


def _response_is_truncated(response: httpx.Response, limit: int) -> bool:
    if response.headers.get("x-aelev-response-truncated") == "bounded":
        return len(response.content) >= limit
    content_range = response.headers.get("content-range", "")
    match = re.fullmatch(r"bytes\s+\d+-(\d+)/(\d+|\*)", content_range)
    if match and match.group(2) != "*":
        return int(match.group(1)) + 1 < int(match.group(2))
    return response.status_code == 206 and len(response.content) >= limit


_META_REFRESH = re.compile(
    r"<meta\b[^>]*\bhttp-equiv\s*=\s*(['\"])refresh\1[^>]*>",
    re.IGNORECASE,
)
_META_CONTENT = re.compile(r"\bcontent\s*=\s*(['\"])(.*?)\1", re.IGNORECASE)
_META_TARGET = re.compile(r"^\s*0\s*;\s*url\s*=\s*(.+?)\s*$", re.IGNORECASE)
_ONLOAD_LOCATION = re.compile(
    r"window\.onload\s*=\s*function\s*\([^)]*\)\s*\{[^{}]{0,2048}?"
    r"window\.location(?:\.href)?\s*=\s*(['\"])(.*?)\1",
    re.IGNORECASE | re.DOTALL,
)


def _client_redirect_target(
    response: httpx.Response, current_url: str
) -> tuple[str, str] | None:
    if not 200 <= response.status_code < 300:
        return None
    content_type = response.headers.get("content-type", "").lower()
    if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
        return None
    prefix = response.content[:32_768].decode("utf-8", errors="replace")
    meta = _META_REFRESH.search(prefix)
    if meta is not None:
        content = _META_CONTENT.search(meta.group(0))
        target = (
            _META_TARGET.fullmatch(content.group(2)) if content is not None else None
        )
        if target is not None:
            return (
                _normalized_redirect_target(
                    current_url,
                    target.group(1).strip(" \t\r\n'\""),
                    "CLIENT_REDIRECT_LOCATION_INVALID",
                ),
                "HTML_META_REFRESH",
            )
    script = _ONLOAD_LOCATION.search(prefix)
    if script is not None:
        return (
            _normalized_redirect_target(
                current_url,
                script.group(2),
                "CLIENT_REDIRECT_LOCATION_INVALID",
            ),
            "HTML_SCRIPT_ONLOAD",
        )
    return None


def _normalized_redirect_target(
    current_url: str, location: str, invalid_code: str
) -> str:
    normalized = normalize_public_url(urljoin(current_url, location))
    if normalized is None:
        raise PermanentFetchError(invalid_code)
    return normalized


def _source_language_localization(
    policy: ExplorationPolicy, language: str
) -> Mapping[str, object]:
    canonical = canonical_language(language)
    raw_profile = policy.definition.get("subject_profile")
    if not isinstance(raw_profile, Mapping):
        return {"state": "NOT_REQUIRED", "language": canonical}
    profile = cast(Mapping[str, object], raw_profile)
    if canonical != canonical_language(str(profile.get("source_language", "en"))):
        return {"state": "PENDING", "language": canonical}
    localized_profile = {
        "subject_area": profile["subject_area"],
        "positive_terms": profile["positive_terms"],
        "excluded_terms": profile["excluded_terms"],
        "excluded_topics": profile["excluded_topics"],
    }
    raw = json.dumps(
        localized_profile,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return {
        "state": "READY",
        "language": canonical,
        "localization_ref": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "localized_profile": localized_profile,
    }


def _literal_cascade_status(
    text: str,
    *,
    languages: tuple[str, ...],
    language_confidence_bps: int | None,
    subject_matches: tuple[str, ...],
    excluded_matches: tuple[str, ...],
) -> str:
    if len(languages) != 1 or (
        language_confidence_bps is not None and language_confidence_bps < 8_000
    ):
        return "AMBIGUOUS_LANGUAGE"
    if subject_matches and excluded_matches:
        return "AMBIGUOUS_CONTEXT"
    if excluded_matches:
        return "LITERAL_EXCLUSION"
    if subject_matches:
        # Profile terms also occur in advertising, navigation and metaphors.
        # Their presence alone does not establish the purpose of this page.
        return "AMBIGUOUS_CONTEXT"
    if len(text) < 120:
        return "INSUFFICIENT_TEXT"
    return "REPRESENTATIVE_SAMPLE_PENDING"


_NON_DOCUMENT_SUFFIXES = {
    ".css",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".pdf",
    ".png",
    ".svg",
    ".webp",
    ".zip",
}


def _distributed_text_sample(
    text: str,
    *,
    title: str = "",
    headings: Sequence[str] = (),
    limit: int = 4_000,
) -> str:
    normalized = " ".join(text.split())
    structural = normalize_search_text(
        " ".join(part for part in (title, *headings) if part.strip())
    )
    if structural and normalized.startswith(structural):
        normalized = normalized[len(structural) :].lstrip()
    if len(structural) >= limit:
        return structural[:limit]
    remaining = limit - len(structural) - (1 if structural else 0)
    if len(normalized) <= remaining:
        body = normalized
    else:
        chunk = max(1, remaining // 3)
        middle = max(0, len(normalized) // 2 - chunk // 2)
        body = " ".join(
            (
                normalized[:chunk],
                normalized[middle : middle + chunk],
                normalized[-chunk:],
            )
        )[:remaining]
    return " ".join(part for part in (structural, body) if part)[:limit]


def _path_group(url: str) -> str:
    segments = [
        segment.casefold()
        for segment in urlsplit(url).path.lstrip("/").split("/")
        if segment
    ]
    return "/".join(segments[:2])


def _near_duplicate_of(
    text: str,
    documents: Sequence[_SubjectDocument],
    *,
    threshold: float = 0.9,
) -> str | None:
    normalized = " ".join(text.casefold().split())
    for document in documents:
        other_normalized = " ".join(document.handoff_text.casefold().split())
        if normalized and normalized == other_normalized:
            return str(document.record["url"])
    tokens = tuple(normalized.split())
    if len(tokens) < 20:
        return None
    shingles = {tuple(tokens[index : index + 5]) for index in range(len(tokens) - 4)}
    if not shingles:
        return None
    for document in documents:
        other_tokens = tuple(document.handoff_text.casefold().split())
        if len(other_tokens) < 20:
            continue
        other = {
            tuple(other_tokens[index : index + 5])
            for index in range(len(other_tokens) - 4)
        }
        union = shingles | other
        if union and len(shingles & other) / len(union) >= threshold:
            return str(document.record["url"])
    return None


@dataclass(frozen=True, slots=True)
class _SubjectDocument:
    record: dict[str, object]
    status: str
    localization_status: str
    localization_ref: str | None
    subject_matches: tuple[str, ...]
    excluded_matches: tuple[str, ...]
    assessment_profile: SemanticSubjectProfile
    handoff_text: str


class DomainTriager:
    EXTRACTOR_VERSION = "base-screening-literal-policy-v1"
    _DATE_PATTERN = re.compile(
        r"\b(19\d{2}|20\d{2})[-/.](0[1-9]|1[0-2])[-/.]([0-3]\d)\b"
    )

    def __init__(
        self,
        fetcher: SnapshotFetcher,
        policy_provider: Callable[[], ExplorationPolicy],
        history_provider: Callable[[str, str, datetime], Mapping[str, int | None]],
        *,
        content_fallback_fetcher: SnapshotFetcher | None = None,
        handoff_builder: ScreeningHandoffBuilder | None = None,
        localization_provider: (
            Callable[[ExplorationPolicy, str], Mapping[str, object]] | None
        ) = None,
    ) -> None:
        self._fetcher = fetcher
        self._content_fallback_fetcher = content_fallback_fetcher
        self._policy_provider = policy_provider
        self._history_provider = history_provider
        self._handoff_builder = handoff_builder or ScreeningHandoffBuilder()
        self._localization_provider = (
            localization_provider or _source_language_localization
        )

    def close(self) -> None:
        close_snapshot_fetcher(self._fetcher)
        close_snapshot_fetcher(self._content_fallback_fetcher)

    @measured_stage("triage.research")
    def triage(self, lease: FrontierLease) -> TriageResult:
        with research_attempt():
            return self._triage(lease)

    def _triage(self, lease: FrontierLease) -> TriageResult:
        snapshot = self._fetcher.fetch(lease.url)
        latest_date: str | None = None
        content_type = snapshot.content_type.lower()
        document = decode_document(
            snapshot.content,
            content_type=content_type,
            declared_charset=snapshot.declared_charset,
            content_languages=snapshot.content_languages,
        )
        decoded = document.text
        searchable = document.searchable_text
        title = ""
        metadata: tuple[str, ...] = ()
        headings: tuple[str, ...] = ()
        machine_readable = content_type in {
            "application/json",
            "application/xml",
            "application/rss+xml",
            "application/atom+xml",
        }
        detected_languages = document.detected_languages
        language_confidence_bps = document.language_confidence_bps
        if content_type in {"text/html", "application/xhtml+xml"}:
            parser = _HtmlText()
            parser.feed(decoded)
            searchable = normalize_search_text(
                " ".join((*parser.metadata, *parser.text))
            )
            if (
                snapshot.truncated
                and len(searchable) < 120
                and self._content_fallback_fetcher is not None
            ):
                try:
                    fallback = self._content_fallback_fetcher.fetch(lease.url)
                except Exception:
                    fallback = None
                if fallback is not None and fallback.content_type.lower() in {
                    "text/html",
                    "application/xhtml+xml",
                }:
                    snapshot = fallback
                    content_type = snapshot.content_type.lower()
                    document = decode_document(
                        snapshot.content,
                        content_type=content_type,
                        declared_charset=snapshot.declared_charset,
                        content_languages=snapshot.content_languages,
                    )
                    decoded = document.text
                    searchable = document.searchable_text
                    parser = _HtmlText()
                    parser.feed(decoded)
                    searchable = normalize_search_text(
                        " ".join((*parser.metadata, *parser.text))
                    )
            title = parser.title[:1000]
            metadata = tuple(parser.metadata[:80])
            headings = tuple(parser.headings)
            machine_readable = machine_readable or parser.machine_readable
            detected_languages, language_confidence_bps = detect_search_text_language(
                searchable
            )
        hostname = (urlsplit(snapshot.final_url).hostname or "").lower()
        page_disposition = detect_page_disposition(
            decoded,
            content_type=content_type,
            truncated=snapshot.truncated,
            site_host=lease.domain_name,
        )
        technical_reason = page_disposition.reason_code
        dates = sorted(
            match.group(0) for match in self._DATE_PATTERN.finditer(searchable)
        )
        if dates:
            latest_date = dates[-1]
        observed_at = datetime.now(UTC)
        content_digest = "sha256:" + hashlib.sha256(snapshot.content).hexdigest()
        history = self._history_provider(lease.frontier_id, content_digest, observed_at)
        policy = self._policy_provider()
        semantic_profile = semantic_profile_from_definition(policy.definition)
        localization_status = "NOT_REQUIRED"
        localization_ref: str | None = None
        literal_subject_matches: tuple[str, ...] = ()
        literal_excluded_matches: tuple[str, ...] = ()
        subject_cascade_status = "NOT_APPLICABLE"
        if technical_reason is not None:
            subject_cascade_status = technical_reason
        representative_sample_complete: bool | None = None
        representative_documents: tuple[dict[str, object], ...] = ()
        documents: list[_SubjectDocument] = []
        chosen_document: _SubjectDocument | None = None
        handoff_text = searchable
        handoff_languages = detected_languages or document.declared_languages
        assessment_profile = semantic_profile
        if semantic_profile is not None:
            root_sample = _distributed_text_sample(
                searchable,
                title=title,
                headings=headings,
            )
            documents = [
                self._subject_document(
                    policy,
                    semantic_profile,
                    url=snapshot.final_url,
                    text=root_sample,
                    languages=detected_languages or document.declared_languages,
                    language_confidence_bps=language_confidence_bps,
                )
            ]
            sample_urls: tuple[str, ...] = ()
            sample_incomplete = snapshot.truncated or not sample_urls
            unique_internal_documents = 0
            for sample_url in sample_urls:
                try:
                    sample_snapshot = self._fetcher.fetch(sample_url)
                    sample_document = decode_document(
                        sample_snapshot.content,
                        content_type=sample_snapshot.content_type.lower(),
                        declared_charset=sample_snapshot.declared_charset,
                        content_languages=sample_snapshot.content_languages,
                    )
                    if sample_snapshot.content_type.lower() not in {
                        "text/html",
                        "application/xhtml+xml",
                    }:
                        sample_incomplete = True
                        documents.append(
                            self._unusable_subject_document(
                                semantic_profile,
                                sample_snapshot.final_url,
                                "NON_HTML",
                            )
                        )
                        continue
                    sample_parser = _HtmlText()
                    sample_parser.feed(sample_document.text)
                    sample_searchable = normalize_search_text(
                        " ".join((*sample_parser.metadata, *sample_parser.text))
                    )
                    if (
                        sample_snapshot.truncated
                        and len(sample_searchable) < 120
                        and self._content_fallback_fetcher is not None
                    ):
                        try:
                            fallback = self._content_fallback_fetcher.fetch(sample_url)
                        except Exception:
                            fallback = None
                        if fallback is not None and fallback.content_type.lower() in {
                            "text/html",
                            "application/xhtml+xml",
                        }:
                            sample_snapshot = fallback
                            sample_document = decode_document(
                                sample_snapshot.content,
                                content_type=sample_snapshot.content_type.lower(),
                                declared_charset=sample_snapshot.declared_charset,
                                content_languages=sample_snapshot.content_languages,
                            )
                            sample_parser = _HtmlText()
                            sample_parser.feed(sample_document.text)
                            sample_searchable = normalize_search_text(
                                " ".join((*sample_parser.metadata, *sample_parser.text))
                            )
                    sample_languages, sample_confidence = detect_search_text_language(
                        sample_searchable
                    )
                    sampled_text = _distributed_text_sample(
                        sample_searchable,
                        title=sample_parser.title[:1000],
                        headings=sample_parser.headings,
                    )
                    duplicate_of = _near_duplicate_of(sampled_text, documents)
                    if duplicate_of is not None:
                        documents.append(
                            self._duplicate_subject_document(
                                semantic_profile,
                                sample_snapshot.final_url,
                                sampled_text,
                                duplicate_of,
                            )
                        )
                        continue
                    documents.append(
                        self._subject_document(
                            policy,
                            semantic_profile,
                            url=sample_snapshot.final_url,
                            text=sampled_text,
                            languages=(
                                sample_languages or sample_document.declared_languages
                            ),
                            language_confidence_bps=sample_confidence,
                        )
                    )
                    unique_internal_documents += 1
                    if sample_snapshot.truncated:
                        sample_incomplete = True
                except Exception as error:
                    sample_incomplete = True
                    documents.append(
                        self._unusable_subject_document(
                            semantic_profile,
                            sample_url,
                            type(error).__name__,
                        )
                    )
            representative_sample_complete = (
                not sample_incomplete and unique_internal_documents > 0
            )
            representative_documents = tuple(item.record for item in documents)
            usable = [
                item
                for item in documents
                if item.status not in {"DUPLICATE", "FETCH_FAILED", "NON_HTML"}
            ]
            pending = next(
                (item for item in usable if item.localization_status != "READY"),
                None,
            )
            positive = next(
                (item for item in usable if item.status == "LITERAL_SUBJECT_MATCH"),
                None,
            )
            ambiguous = next(
                (
                    item
                    for item in usable
                    if item.status in {"AMBIGUOUS_CONTEXT", "AMBIGUOUS_LANGUAGE"}
                ),
                None,
            )
            excluded = next(
                (item for item in usable if item.status == "LITERAL_EXCLUSION"),
                None,
            )
            insufficient = next(
                (item for item in usable if item.status == "INSUFFICIENT_TEXT"),
                None,
            )
            chosen = positive or ambiguous or pending or excluded or usable[0]
            chosen_document = chosen
            localization_status = chosen.localization_status
            localization_ref = chosen.localization_ref
            literal_subject_matches = tuple(
                dict.fromkeys(
                    match for item in usable for match in item.subject_matches
                )
            )
            literal_excluded_matches = tuple(
                dict.fromkeys(
                    match for item in usable for match in item.excluded_matches
                )
            )
            assessment_profile = chosen.assessment_profile
            handoff_text = chosen.handoff_text
            chosen_languages = chosen.record.get("languages")
            if isinstance(chosen_languages, list):
                handoff_languages = tuple(
                    value
                    for value in cast(list[object], chosen_languages)
                    if isinstance(value, str)
                )
            if positive is not None:
                subject_cascade_status = "LITERAL_SUBJECT_MATCH"
            elif ambiguous is not None:
                subject_cascade_status = ambiguous.status
                assessment_profile = ambiguous.assessment_profile
                handoff_text = ambiguous.handoff_text
                localization_status = ambiguous.localization_status
                localization_ref = ambiguous.localization_ref
            elif pending is not None:
                subject_cascade_status = "LOCALIZATION_PENDING"
            elif not representative_sample_complete:
                subject_cascade_status = "REPRESENTATIVE_SAMPLE_PENDING"
            elif excluded is not None:
                subject_cascade_status = "LITERAL_EXCLUSION"
            elif insufficient is not None:
                subject_cascade_status = "INSUFFICIENT_TEXT"
            else:
                subject_cascade_status = "LITERAL_SUBJECT_MISMATCH"
        if assessment_profile is None:
            assessment = ScreeningEvidence(
                status="NOT_REQUESTED",
                profile_ref=(
                    assessment_profile.reference
                    if assessment_profile is not None
                    else None
                ),
                error_code=None,
            )
        else:
            assessment = self._handoff_builder.prepare(
                handoff_text,
                languages=handoff_languages,
                profile=assessment_profile,
            )
        features = ExtractedFeatures(
            extractor_version=self.EXTRACTOR_VERSION,
            hostname_labels=tuple(hostname.rstrip(".").split(".")),
            content_type=content_type,
            character_encoding=document.encoding,
            encoding_source=document.encoding_source,
            declared_languages=document.declared_languages,
            detected_languages=detected_languages,
            language_confidence_bps=language_confidence_bps,
            language_detector_version=document.language_detector_version,
            text_normalizer_version=document.text_normalizer_version,
            semantic_status=assessment.status,
            semantic_profile_ref=assessment.profile_ref,
            semantic_error_code=assessment.error_code,
            machine_readable=machine_readable,
            truncated=snapshot.truncated,
            title=title,
            metadata=metadata,
            headings=headings,
            text_excerpt=" ".join(searchable.split())[:12_000],
            latest_content_date=latest_date,
            content_age_years=content_age_years(latest_date),
            last_change_interval_hours=history["last_change_interval_hours"],
            unchanged_for_days=history["unchanged_for_days"],
            semantic_request=assessment.request_payload,
            localization_status=localization_status,
            localization_ref=localization_ref,
            literal_subject_matches=literal_subject_matches,
            literal_excluded_matches=literal_excluded_matches,
            subject_cascade_status=subject_cascade_status,
            filter_stage="BASE",
            representative_sample_complete=representative_sample_complete,
            representative_documents=representative_documents,
            page_disposition=page_disposition.state,
            page_disposition_detector_version=page_disposition.detector_version,
            page_disposition_evidence=page_disposition.matched_signatures,
        ).with_semantic_assessment(assessment)
        if chosen_document is not None and chosen_document.status in {
            "AMBIGUOUS_CONTEXT",
            "AMBIGUOUS_LANGUAGE",
        }:
            features = self._subject_document_features(
                features, chosen_document, assessment
            )
        decision = evaluate_policy(policy, features)
        negative = (
            localization_status == "READY"
            and not snapshot.truncated
            and (language_confidence_bps or 0) >= 6000
            and len(literal_excluded_matches) > len(literal_subject_matches)
        )
        if assessment_profile is not None and localization_status != "READY":
            decision = PolicyDecision("RECHECK", ("POLICY_LOCALIZATION_PENDING",))
        elif technical_reason is not None:
            decision = PolicyDecision("SKIP", (technical_reason,))
        else:
            decision = PolicyDecision(
                "SKIP" if negative else "RECHECK",
                (
                    "POLICY_LITERAL_EXCLUSION"
                    if negative
                    else "POLICY_NEXT_STAGE_PENDING",
                ),
            )
        if chosen_document is not None:
            self._record_subject_decision(chosen_document, assessment, decision)
        from base_screening.repository import ResearchSnapshot

        snapshot_id = "snapshot:" + str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"urn:aelev:web-snapshot:{lease.frontier_id}:{content_digest}",
            )
        )
        captured_snapshot = ResearchSnapshot(
            snapshot_id,
            lease.url,
            snapshot.final_url,
            content_type,
            len(snapshot.content),
            content_digest,
            gzip.compress(snapshot.content, mtime=0),
            observed_at,
        )
        return TriageResult(
            state=decision.state,
            policy_version=policy.reference,
            reason_codes=decision.reason_codes,
            resolved_url=snapshot.final_url,
            protocol=urlsplit(snapshot.final_url).scheme.upper(),
            content_type=content_type,
            content_bytes=len(snapshot.content),
            content_digest=content_digest,
            latest_content_date=latest_date,
            observed_at=observed_at,
            extracted_features=features.as_dict(),
            redirect_chain=snapshot.redirect_chain,
            captured_snapshot=captured_snapshot,
        )

    @staticmethod
    def _subject_document_features(
        features: ExtractedFeatures,
        document: _SubjectDocument,
        assessment: ScreeningEvidence,
    ) -> ExtractedFeatures:
        return replace(
            features,
            subject_cascade_status=document.status,
            localization_status=document.localization_status,
            localization_ref=document.localization_ref,
            literal_subject_matches=document.subject_matches,
            literal_excluded_matches=document.excluded_matches,
        ).with_semantic_assessment(assessment)

    @staticmethod
    def _record_subject_decision(
        document: _SubjectDocument,
        assessment: ScreeningEvidence,
        decision: PolicyDecision,
    ) -> None:
        document.record.update(
            handoff_status=assessment.status,
            handoff_request=assessment.request_payload,
            policy_state=decision.state,
            policy_reason_codes=list(decision.reason_codes),
        )

    @measured_stage("triage.subject_document")
    def _subject_document(
        self,
        policy: ExplorationPolicy,
        default_profile: SemanticSubjectProfile,
        *,
        url: str,
        text: str,
        languages: tuple[str, ...],
        language_confidence_bps: int | None,
    ) -> _SubjectDocument:
        original_languages = languages
        languages = canonical_languages(languages)
        localization: Mapping[str, object]
        if languages:
            localization = self._localization_provider(policy, languages[0])
        else:
            localization = {"state": "READY"}
        localization_status = str(localization.get("state", "PENDING"))
        localization_ref_value = localization.get("localization_ref")
        localization_ref = (
            str(localization_ref_value) if localization_ref_value is not None else None
        )
        profile = default_profile
        subject_matches: tuple[str, ...] = ()
        excluded_matches: tuple[str, ...] = ()
        status = "LOCALIZATION_PENDING"
        localized_value = localization.get("localized_profile")
        if localization_status == "READY" and isinstance(localized_value, Mapping):
            localized = cast(Mapping[str, object], localized_value)
            profile = build_screening_profile(
                str(localized["subject_area"]),
                tuple(cast(list[str], localized["positive_terms"])),
                tuple(cast(list[str], localized["excluded_topics"])),
                tuple(cast(list[str], localized["excluded_terms"])),
            )
            subject_matches = matched_literal_terms(
                text,
                (profile.subject_area, *profile.positive_terms),
            )
            excluded_matches = matched_literal_terms(
                text,
                (*profile.excluded_terms, *profile.excluded_topics),
            )
            status = _literal_cascade_status(
                text,
                languages=languages,
                language_confidence_bps=language_confidence_bps,
                subject_matches=subject_matches,
                excluded_matches=excluded_matches,
            )
        elif not languages:
            status = "AMBIGUOUS_LANGUAGE"
        else:
            partial_value = localization.get("partial_profile")
            if isinstance(partial_value, Mapping):
                partial = cast(Mapping[str, object], partial_value)
                subject_matches = matched_literal_terms(
                    text,
                    (
                        str(partial["subject_area"]),
                        *cast(list[str], partial["positive_terms"]),
                    ),
                )
                if subject_matches:
                    localization_status = "PARTIAL"
                    status = "AMBIGUOUS_CONTEXT"
                    # Keep every original criterion, including exclusions not
                    # translated yet. Never classify a reduced subject profile.
                    profile = default_profile
        record: dict[str, object] = {
            "url": url,
            "path_group": _path_group(url),
            "text_digest": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
            "text_excerpt": text,
            "languages": list(languages),
            "language_contexts": [
                language_context(value).as_dict() for value in original_languages
            ],
            "language_confidence_bps": language_confidence_bps,
            "localization_status": localization_status,
            "localization_ref": localization_ref,
            "literal_subject_matches": list(subject_matches),
            "literal_excluded_matches": list(excluded_matches),
            "cascade_status": status,
        }
        return _SubjectDocument(
            record=record,
            status=status,
            localization_status=localization_status,
            localization_ref=localization_ref,
            subject_matches=subject_matches,
            excluded_matches=excluded_matches,
            assessment_profile=profile,
            handoff_text=text,
        )

    @staticmethod
    def _unusable_subject_document(
        profile: SemanticSubjectProfile,
        url: str,
        error: str,
    ) -> _SubjectDocument:
        return _SubjectDocument(
            record={
                "url": url,
                "path_group": _path_group(url),
                "cascade_status": "FETCH_FAILED" if error != "NON_HTML" else error,
                "error": error,
            },
            status="FETCH_FAILED" if error != "NON_HTML" else error,
            localization_status="NOT_AVAILABLE",
            localization_ref=None,
            subject_matches=(),
            excluded_matches=(),
            assessment_profile=profile,
            handoff_text="",
        )

    @staticmethod
    def _duplicate_subject_document(
        profile: SemanticSubjectProfile,
        url: str,
        text: str,
        duplicate_of: str,
    ) -> _SubjectDocument:
        return _SubjectDocument(
            record={
                "url": url,
                "path_group": _path_group(url),
                "text_digest": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
                "cascade_status": "DUPLICATE",
                "duplicate_of": duplicate_of,
            },
            status="DUPLICATE",
            localization_status="NOT_REQUIRED",
            localization_ref=None,
            subject_matches=(),
            excluded_matches=(),
            assessment_profile=profile,
            handoff_text=text,
        )


class TriageWorker:
    def __init__(
        self,
        repository: Repository,
        triager: DomainTriager,
        *,
        worker_id: str,
        lease_seconds: int,
        max_attempts: int,
        retry_seconds: int,
        recheck_seconds: int,
        technical_recheck_seconds: int = 31_536_000,
        domain_name_scope: str | None = None,
        frontier_id_scope: str | None = None,
        batch_request_id: str | None = None,
    ) -> None:
        if technical_recheck_seconds <= 0:
            raise ValueError("technical recheck interval must be positive")
        self._repository = repository
        self._triager = triager
        self._worker_id = worker_id
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts
        self._retry_seconds = retry_seconds
        self._recheck_seconds = recheck_seconds
        self._technical_recheck_seconds = technical_recheck_seconds
        self._repair_exhausted_reads = batch_request_id is None
        self._domain_name_scope = domain_name_scope
        self._frontier_id_scope = frontier_id_scope
        self._batch_request_id = batch_request_id
        self._prefer_discovered = True

    def close(self) -> None:
        try:
            self._repository.unregister_worker(self._worker_id)
        except SQLAlchemyError:
            logging.getLogger(__name__).warning(
                "frontier_worker_unregister_failed",
                extra={
                    "operation": "triage-worker-unregister",
                    "outcome": "RETRY",
                    "worker_id": self._worker_id,
                },
            )
        finally:
            self._triager.close()

    @measured_stage("triage.iteration")
    def run_once(self) -> bool:
        if self._repair_exhausted_reads:
            try:
                repaired = self._repository.defer_exhausted_frontier(
                    recheck_seconds=self._technical_recheck_seconds,
                    domain_name_scope=self._domain_name_scope,
                )
            except OperationalError:
                logging.getLogger(__name__).warning(
                    "technical_recheck_recovery_deferred",
                    extra={
                        "operation": "triage-recovery",
                        "outcome": "RETRY",
                        "reason_code": "TECHNICAL_RECHECK_STORAGE_UNAVAILABLE",
                    },
                )
                return False
            if repaired:
                return True
            self._repair_exhausted_reads = False
        lease = self._repository.claim_frontier(
            worker_id=self._worker_id,
            lease_seconds=self._lease_seconds,
            domain_name_scope=self._domain_name_scope,
            prefer_discovered=self._prefer_discovered,
            **(
                {
                    "frontier_id_scope": self._frontier_id_scope,
                    "batch_request_id": self._batch_request_id,
                }
                if self._batch_request_id is not None
                else {}
            ),
        )
        if lease is None:
            return False
        self._prefer_discovered = not self._prefer_discovered
        heartbeat_stop = threading.Event()
        lease_lost = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat,
            args=(lease, heartbeat_stop, lease_lost),
            daemon=True,
        )
        heartbeat.start()
        with TRACER.start_as_current_span("base_screening.triage") as span:
            span.set_attribute("aelev.frontier.id", lease.frontier_id)
            span.set_attribute("aelev.worker.id", self._worker_id)
            span.set_attribute("aelev.attempt.count", lease.attempt_count)
            span.set_attribute("aelev.queue_age_ms", lease.queue_age_ms)
            try:
                result = self._triager.triage(lease)
            except Exception as error:
                heartbeat_stop.set()
                heartbeat.join(timeout=2.0)
                if lease_lost.is_set():
                    self._log_lost_lease(lease, span)
                    return True
                state, reason, retry = self._failure(error, lease.attempt_count)
                try:
                    self._repository.fail_frontier(
                        lease,
                        worker_id=self._worker_id,
                        state=state,
                        reason_code=reason,
                        retry_seconds=(
                            self._technical_recheck_seconds
                            if state == "RECHECK"
                            else self._retry_seconds
                            if retry
                            else None
                        ),
                        consume_attempt=not (
                            isinstance(error, GatewayError)
                            and error.code
                            in {
                                "EGRESS_CONCURRENCY_LIMIT",
                                "EGRESS_IDENTITY_CONCURRENCY_LIMIT",
                                "EGRESS_GATEWAY_UNAVAILABLE",
                            }
                        ),
                        policy_version="unavailable",
                    )
                except ValueError:
                    self._log_lost_lease(lease, span)
                    return True
                span.set_attribute("aelev.outcome", state)
                span.set_attribute("aelev.reason.code", reason)
                logging.getLogger(__name__).warning(
                    "triage_failed",
                    extra={
                        "operation": "triage",
                        "outcome": state,
                        "reason_code": reason,
                        "frontier_id": lease.frontier_id,
                        "worker_id": self._worker_id,
                        "attempt_count": lease.attempt_count,
                    },
                )
                return True
            heartbeat_stop.set()
            heartbeat.join(timeout=2.0)
            if lease_lost.is_set():
                self._log_lost_lease(lease, span)
                return True
            recheck = None
            skip_recheck_stage = None
            if result.state == "SKIP":
                skip_recheck_stage = next_skip_recheck_stage(lease.skip_recheck_stage)
                recheck = skip_recheck_seconds(skip_recheck_stage)
            elif result.state == "RECHECK":
                recheck = self._recheck_seconds
            try:
                self._repository.finish_triage(
                    lease,
                    worker_id=self._worker_id,
                    result=result,
                    recheck_seconds=recheck,
                    skip_recheck_stage=skip_recheck_stage,
                )
            except ValueError:
                self._log_lost_lease(lease, span)
                return True
            reason_code = ",".join(result.reason_codes)
            span.set_attribute("aelev.outcome", result.state)
            span.set_attribute("aelev.reason.code", reason_code)
            logging.getLogger(__name__).info(
                "triage_completed",
                extra={
                    "operation": "triage",
                    "outcome": result.state,
                    "queue_age_ms": lease.queue_age_ms,
                    "reason_code": reason_code,
                    "frontier_id": lease.frontier_id,
                    "worker_id": self._worker_id,
                    "attempt_count": lease.attempt_count,
                },
            )
        return True

    def _heartbeat(
        self,
        lease: FrontierLease,
        stop: threading.Event,
        lease_lost: threading.Event,
    ) -> None:
        interval = max(2.0, self._lease_seconds / 3)
        while not stop.wait(interval):
            try:
                renewed = self._repository.heartbeat_frontier(
                    lease,
                    worker_id=self._worker_id,
                    lease_seconds=self._lease_seconds,
                )
            except Exception:
                renewed = False
            if not renewed:
                lease_lost.set()
                return

    def _log_lost_lease(self, lease: FrontierLease, span: object) -> None:
        cast_span = cast(trace.Span, span)
        cast_span.set_attribute("aelev.outcome", "LEASE_LOST")
        cast_span.set_attribute("aelev.reason.code", "FRONTIER_LEASE_LOST")
        logging.getLogger(__name__).warning(
            "triage_lease_lost",
            extra={
                "operation": "triage",
                "outcome": "LEASE_LOST",
                "reason_code": "FRONTIER_LEASE_LOST",
                "frontier_id": lease.frontier_id,
                "worker_id": self._worker_id,
                "attempt_count": lease.attempt_count,
            },
        )

    def _failure(self, error: Exception, attempt_count: int) -> tuple[str, str, bool]:
        if isinstance(error, PermanentFetchError):
            return "BLOCKED", str(error), False
        if isinstance(error, GatewayError):
            if error.code in {
                "EGRESS_CONCURRENCY_LIMIT",
                "EGRESS_IDENTITY_CONCURRENCY_LIMIT",
                "EGRESS_GATEWAY_UNAVAILABLE",
            }:
                return "RETRY_SCHEDULED", error.code, True
            if error.code == "EGRESS_DNS_NOT_FOUND":
                return "RECHECK", error.code, False
            transient = error.code in {
                "EGRESS_CONCURRENCY_LIMIT",
                "EGRESS_DNS_TEMPORARY",
                "EGRESS_DNS_UNAVAILABLE",
                "EGRESS_UPSTREAM_FAILED",
                "EGRESS_UPSTREAM_TIMEOUT",
                "EGRESS_GATEWAY_UNAVAILABLE",
                "EGRESS_LIMIT_INVALID",
            }
            if transient and attempt_count < self._max_attempts:
                return "RETRY_SCHEDULED", error.code, True
            return (
                "RECHECK" if transient else "BLOCKED",
                error.code,
                False,
            )
        if isinstance(error, httpx.HTTPStatusError):
            code = error.response.status_code
            if code in {401, 403}:
                return "BLOCKED", "PUBLIC_ACCESS_RESTRICTED", False
            if code in {404, 410}:
                return "RECHECK", "PUBLIC_DOCUMENT_NOT_FOUND", False
            if (code == 429 or code >= 500) and attempt_count < self._max_attempts:
                return "RETRY_SCHEDULED", "TRANSIENT_FETCH_FAILURE", True
        if (
            isinstance(error, httpx.TransportError)
            and attempt_count < self._max_attempts
        ):
            return "RETRY_SCHEDULED", "TRANSIENT_FETCH_FAILURE", True
        return "RECHECK", "RETRY_BUDGET_EXHAUSTED", False
