"""Official IANA catalogue and ICANN CZDS HTTP clients."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import cast
from urllib.parse import urljoin, urlsplit

import httpx

IANA_TLD_URL = "https://data.iana.org/TLD/tlds-alpha-by-domain.txt"
IANA_ROOT_DB_URL = "https://www.iana.org/domains/root/db"
CZDS_AUTH_URL = "https://account-api.icann.org/api/authenticate"
CZDS_LINKS_URL = "https://czds-api.icann.org/czds/downloads/links"
CZDS_REQUESTS_URL = "https://czds-api.icann.org/czds/requests/all"
CZDS_DOWNLOAD_HOST = "czds-download-api.icann.org"


class IncompleteDownloadError(IOError):
    """The provider response ended before the advertised zone file boundary."""


@dataclass(frozen=True, slots=True)
class TldEntry:
    zone_name: str
    zone_type: str | None = None
    manager_name: str | None = None
    delegation_url: str | None = None


@dataclass(frozen=True, slots=True)
class TldSnapshot:
    revision: str
    digest: str
    entries: tuple[TldEntry, ...]


@dataclass(frozen=True, slots=True)
class CzdsZoneLink:
    zone_name: str
    url: str
    provider_revision: str
    content_length: int | None


@dataclass(frozen=True, slots=True)
class CzdsAvailableZone:
    zone_name: str
    url: str


@dataclass(frozen=True, slots=True)
class CzdsGrantStatus:
    request_id: str
    zone_name: str
    status: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None
    auto_renew: bool


class IanaClient:
    _VERSION = re.compile(r"^# Version ([0-9]{10}), Last Updated .+ UTC$")

    def __init__(
        self,
        *,
        timeout_seconds: float = 30,
        max_catalog_bytes: int = 1_000_000,
        max_root_db_bytes: int = 5_000_000,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_catalog_bytes = max_catalog_bytes
        self._max_root_db_bytes = max_root_db_bytes
        self._transport = transport

    def fetch(self) -> TldSnapshot:
        catalog = self._get_exact(IANA_TLD_URL, self._max_catalog_bytes)
        try:
            lines = catalog.decode("ascii").splitlines()
        except UnicodeDecodeError as error:
            raise ValueError("IANA catalogue is not ASCII") from error
        if not lines or (match := self._VERSION.fullmatch(lines[0])) is None:
            raise ValueError("IANA catalogue version is invalid")
        names = tuple(line.lower() for line in lines[1:] if line)
        if len(names) < 1_000 or names != tuple(sorted(set(names))):
            raise ValueError("IANA catalogue entries are incomplete or unordered")
        managers = self._root_database()
        return TldSnapshot(
            match.group(1),
            f"sha256:{hashlib.sha256(catalog).hexdigest()}",
            tuple(
                TldEntry(name, *managers.get(name, (None, None, None)))
                for name in names
            ),
        )

    def _root_database(self) -> dict[str, tuple[str, str, str]]:
        content = self._get_exact(IANA_ROOT_DB_URL, self._max_root_db_bytes)
        parser = _RootDatabaseParser()
        parser.feed(content.decode("utf-8"))
        return parser.entries

    def _get_exact(self, url: str, limit: int) -> bytes:
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            response = client.get(url)
        if response.is_redirect:
            raise ValueError("official endpoint redirect is forbidden")
        response.raise_for_status()
        if len(response.content) > limit:
            raise ValueError("official endpoint response is too large")
        return response.content


class _RootDatabaseParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._cells: list[list[str]] | None = None
        self._href: str | None = None
        self.entries: dict[str, tuple[str, str, str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._cells = []
            self._href = None
        elif tag == "td" and self._cells is not None:
            self._cells.append([])
        elif tag == "a" and self._cells:
            self._href = dict(attrs).get("href")

    def handle_data(self, data: str) -> None:
        if self._cells:
            self._cells[-1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "tr" or self._cells is None:
            return
        cells = tuple(" ".join(cell).strip() for cell in self._cells)
        if len(cells) >= 3 and cells[0].startswith(".") and self._href:
            self.entries[cells[0][1:].lower()] = (
                cells[1],
                cells[2],
                urljoin(IANA_ROOT_DB_URL, self._href),
            )
        self._cells = None


class CzdsClient:
    """Restricted streaming implementation of the official CZDS API workflow."""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        timeout_seconds: float = 120,
        metadata_limit: int = 5_000_000,
        zone_limit: int = 8_000_000_000,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not username or not password:
            raise ValueError("CZDS credentials are required")
        self._username = username
        self._password = password
        self._timeout = timeout_seconds
        self._metadata_limit = metadata_limit
        self._zone_limit = zone_limit
        self._transport = transport
        self._token: str | None = None

    def links(self, allowed_zones: set[str]) -> tuple[CzdsZoneLink, ...]:
        return self.resolve_links(self.catalogue(), allowed_zones)

    def catalogue(self) -> tuple[CzdsAvailableZone, ...]:
        response = self._request("GET", CZDS_LINKS_URL)
        if len(response.content) > self._metadata_limit:
            raise ValueError("CZDS links response is too large")
        document = cast(object, response.json())
        if not isinstance(document, list):
            raise ValueError("CZDS links response is invalid")
        result: list[CzdsAvailableZone] = []
        for raw in cast(list[object], document):
            if not isinstance(raw, str):
                raise ValueError("CZDS link is invalid")
            parsed = urlsplit(raw)
            match = re.fullmatch(r"/czds/downloads/([^/]+)\.zone", parsed.path)
            if (
                parsed.scheme != "https"
                or parsed.hostname != CZDS_DOWNLOAD_HOST
                or parsed.query
                or parsed.fragment
                or match is None
            ):
                raise ValueError("CZDS link escaped the approved download scope")
            zone = match.group(1).lower()
            result.append(CzdsAvailableZone(zone, raw))
        return tuple(sorted(result, key=lambda item: item.zone_name))

    def grant_statuses(self) -> tuple[CzdsGrantStatus, ...]:
        """Return the latest request status and expiry for every requested zone."""
        page = 0
        page_size = 100
        latest: dict[str, CzdsGrantStatus] = {}
        while page < 100:
            response = self._request(
                "POST",
                CZDS_REQUESTS_URL,
                json_body={
                    "status": "",
                    "filter": "",
                    "pagination": {"size": page_size, "page": page},
                    "sort": {"field": "created", "direction": "desc"},
                },
            )
            if len(response.content) > self._metadata_limit:
                raise ValueError("CZDS requests response is too large")
            document = cast(object, response.json())
            if not isinstance(document, dict):
                raise ValueError("CZDS requests response is invalid")
            raw_requests = cast(dict[str, object], document).get("requests")
            total = cast(dict[str, object], document).get("totalRequests")
            if not isinstance(raw_requests, list) or not isinstance(total, int):
                raise ValueError("CZDS requests response is invalid")
            for raw in cast(list[object], raw_requests):
                item = _grant_status(raw)
                current = latest.get(item.zone_name)
                if current is None or item.updated_at > current.updated_at:
                    latest[item.zone_name] = item
            page += 1
            if not raw_requests or page * page_size >= total:
                return tuple(sorted(latest.values(), key=lambda item: item.zone_name))
        raise ValueError("CZDS requests pagination exceeded the safety limit")

    def resolve_links(
        self,
        catalogue: tuple[CzdsAvailableZone, ...],
        allowed_zones: set[str],
    ) -> tuple[CzdsZoneLink, ...]:
        result: list[CzdsZoneLink] = []
        for available in catalogue:
            if available.zone_name not in allowed_zones:
                continue
            head = self._request("HEAD", available.url)
            revision = _provider_revision(available.url, head.headers)
            raw_length = head.headers.get("content-length")
            content_length = int(raw_length) if raw_length is not None else None
            result.append(
                CzdsZoneLink(
                    available.zone_name,
                    available.url,
                    revision,
                    content_length,
                )
            )
        return tuple(sorted(result, key=lambda item: item.zone_name))

    def refresh_link(self, link: CzdsZoneLink) -> CzdsZoneLink:
        """Pin current metadata immediately before acquiring one known zone."""
        return self.resolve_links(
            (CzdsAvailableZone(link.zone_name, link.url),), {link.zone_name}
        )[0]

    def download(
        self,
        link: CzdsZoneLink,
        destination: Path,
        *,
        checkpoint: Callable[[], None] | None = None,
        progress: Callable[[int], None] | None = None,
    ) -> tuple[str, int, bool]:
        token = self._token or self._authenticate()
        destination.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        total = destination.stat().st_size if destination.exists() else 0
        if link.content_length is not None and total > link.content_length:
            destination.unlink()
            total = 0
        if total:
            with destination.open("rb") as existing:
                while chunk := existing.read(1024 * 1024):
                    digest.update(chunk)
        if link.content_length is not None and total == link.content_length:
            with destination.open("rb") as stream:
                magic = stream.read(2)
            return f"sha256:{digest.hexdigest()}", total, magic == b"\x1f\x8b"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept-Encoding": "identity",
        }
        if total:
            headers["Range"] = f"bytes={total}-"
        expected_total = link.content_length
        with (
            httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client,
            client.stream("GET", link.url, headers=headers) as response,
        ):
            response.raise_for_status()
            observed = _provider_revision(link.url, response.headers)
            if observed != link.provider_revision:
                raise TimeoutError("CZDS revision changed before download")
            mode = "wb"
            expected_response_bytes: int | None = None
            if total and response.status_code == 206:
                content_range = response.headers.get("content-range", "")
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                if match is None or int(match.group(1)) != total:
                    raise ValueError("CZDS range response does not continue the spool")
                range_end = int(match.group(2))
                range_total = int(match.group(3))
                if range_end < total or range_end >= range_total:
                    raise ValueError("CZDS range response boundaries are invalid")
                if expected_total is not None and range_total != expected_total:
                    raise TimeoutError("CZDS size changed before download completed")
                expected_total = range_total
                expected_response_bytes = range_end - total + 1
                mode = "ab"
            elif total:
                total = 0
                digest = hashlib.sha256()
            elif response.status_code == 206:
                raise ValueError(
                    "CZDS returned a partial response without a resume request"
                )
            response_start = total
            with destination.open(mode) as output:
                for chunk in response.iter_raw():
                    if checkpoint is not None:
                        checkpoint()
                    total += len(chunk)
                    if total > self._zone_limit:
                        raise ValueError("CZDS zone file is too large")
                    output.write(chunk)
                    digest.update(chunk)
                    if progress is not None:
                        progress(total)
                output.flush()
                os.fsync(output.fileno())
            received = total - response_start
            if (
                expected_response_bytes is not None
                and received != expected_response_bytes
            ):
                raise IncompleteDownloadError(
                    "CZDS range response ended before its declared boundary"
                )
            if expected_total is not None and total != expected_total:
                raise IncompleteDownloadError(
                    f"CZDS download is incomplete: received {total} of "
                    f"{expected_total} bytes"
                )
        with destination.open("rb") as stream:
            magic = stream.read(2)
        return f"sha256:{digest.hexdigest()}", total, magic == b"\x1f\x8b"

    def _authenticate(self) -> str:
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            response = client.post(
                CZDS_AUTH_URL,
                json={"username": self._username, "password": self._password},
                headers={"Accept": "application/json"},
            )
        response.raise_for_status()
        if len(response.content) > self._metadata_limit:
            raise ValueError("CZDS authentication response is too large")
        document = cast(object, response.json())
        if not isinstance(document, dict):
            raise ValueError("CZDS authentication response is invalid")
        token = cast(dict[str, object], document).get("accessToken")
        if not isinstance(token, str) or not token:
            raise ValueError("CZDS authentication token is absent")
        self._token = token
        return token

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, object] | None = None,
    ) -> httpx.Response:
        token = self._token or self._authenticate()
        for attempt in range(2):
            with httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.request(
                    method,
                    url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        **({"Accept-Encoding": "identity"} if method == "HEAD" else {}),
                    },
                    json=json_body,
                )
            if response.status_code == 401 and attempt == 0:
                self._token = None
                token = self._authenticate()
                continue
            if response.is_redirect:
                raise ValueError("CZDS redirect is forbidden")
            response.raise_for_status()
            return response
        raise AssertionError("CZDS authorization retry must terminate")


def _grant_status(raw: object) -> CzdsGrantStatus:
    if not isinstance(raw, dict):
        raise ValueError("CZDS request item is invalid")
    item = cast(dict[str, object], raw)
    request_id = item.get("requestId")
    zone_name = item.get("tld")
    status = item.get("status")
    auto_renew = item.get("auto_renew")
    if (
        not isinstance(request_id, str)
        or not isinstance(zone_name, str)
        or not re.fullmatch(r"[a-z0-9-]{1,63}", zone_name.lower())
        or not isinstance(status, str)
        or not isinstance(auto_renew, bool)
    ):
        raise ValueError("CZDS request item is invalid")
    expires_raw = item.get("expired")
    return CzdsGrantStatus(
        request_id=request_id,
        zone_name=zone_name.lower(),
        status=status,
        created_at=_api_datetime(item.get("created"), "created"),
        updated_at=_api_datetime(item.get("last_updated"), "last_updated"),
        expires_at=(
            _api_datetime(expires_raw, "expired")
            if expires_raw is not None and expires_raw != ""
            else None
        ),
        auto_renew=auto_renew,
    )


def _api_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"CZDS request {field} is invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"CZDS request {field} is invalid") from error
    if result.tzinfo is None:
        raise ValueError(f"CZDS request {field} has no timezone")
    return result


def credentials_from_json(value: str) -> tuple[str, str]:
    try:
        document_object: object = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("CZDS credentials JSON is invalid") from error
    if not isinstance(document_object, dict):
        raise ValueError("CZDS credentials JSON is invalid")
    document = cast(dict[str, object], document_object)
    username = document.get("username")
    password = document.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise ValueError("CZDS username and password must be strings")
    return username, password


def _provider_revision(url: str, headers: httpx.Headers) -> str:
    for key in ("etag", "last-modified"):
        if value := headers.get(key):
            return f"{key}:{value}"
    return f"url-sha256:{hashlib.sha256(url.encode()).hexdigest()}"
