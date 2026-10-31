from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from zone_ingestion.catalog import (
    CZDS_AUTH_URL,
    CZDS_LINKS_URL,
    CZDS_REQUESTS_URL,
    CzdsClient,
    CzdsZoneLink,
    IncompleteDownloadError,
)


def test_czds_refreshes_one_known_zone_before_download() -> None:
    stale = CzdsZoneLink(
        "research",
        "https://czds-download-api.icann.org/czds/downloads/research.zone",
        'etag:"old"',
        10,
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        assert request.method == "HEAD"
        assert str(request.url) == stale.url
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(
            200, headers={"etag": '"current"', "content-length": "17"}
        )

    client = CzdsClient(
        username="not-used",
        password="not-used",
        transport=httpx.MockTransport(handler),
    )
    client._token = "token"  # pyright: ignore[reportPrivateUsage]

    current = client.refresh_link(stale)

    assert current.zone_name == stale.zone_name
    assert current.url == stale.url
    assert current.provider_revision == 'etag:"current"'
    assert current.content_length == 17
    assert stale.provider_revision == 'etag:"old"'
    assert calls == ["HEAD"]


def test_czds_grant_statuses_read_expiry_and_latest_request() -> None:
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == CZDS_REQUESTS_URL
        assert request.method == "POST"
        document = json.loads(request.content)
        page = document["pagination"]["page"]
        pages.append(page)
        if page == 0:
            return httpx.Response(
                200,
                json={
                    "requests": [
                        {
                            "requestId": "request-new",
                            "tld": "aaa",
                            "status": "Approved",
                            "created": "2026-09-07T10:41:11Z",
                            "last_updated": "2026-09-11T18:48:27Z",
                            "expired": "2027-09-11T23:59:59Z",
                            "auto_renew": True,
                        },
                        {
                            "requestId": "request-old",
                            "tld": "aaa",
                            "status": "Expired",
                            "created": "2025-09-07T10:41:11Z",
                            "last_updated": "2025-09-11T18:48:27Z",
                            "expired": "2026-09-11T23:59:59Z",
                            "auto_renew": False,
                        },
                    ],
                    "totalRequests": 101,
                },
            )
        return httpx.Response(
            200,
            json={
                "requests": [
                    {
                        "requestId": "request-com",
                        "tld": "com",
                        "status": "Approved",
                        "created": "2026-01-01T00:00:00Z",
                        "last_updated": "2026-01-02T00:00:00Z",
                        "expired": "2037-08-09T23:59:59Z",
                        "auto_renew": False,
                    }
                ],
                "totalRequests": 101,
            },
        )

    client = CzdsClient(
        username="not-used",
        password="not-used",
        transport=httpx.MockTransport(handler),
    )
    client._token = "token"  # pyright: ignore[reportPrivateUsage]

    statuses = client.grant_statuses()

    assert pages == [0, 1]
    assert [item.zone_name for item in statuses] == ["aaa", "com"]
    assert statuses[0].request_id == "request-new"
    assert statuses[0].expires_at is not None
    assert statuses[0].expires_at.isoformat() == "2027-09-11T23:59:59+00:00"
    assert statuses[0].auto_renew is True


def test_czds_catalogue_refreshes_expired_token_once() -> None:
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), request.headers.get("authorization")))
        if str(request.url) == CZDS_AUTH_URL:
            return httpx.Response(200, json={"accessToken": "fresh-token"})
        assert str(request.url) == CZDS_LINKS_URL
        if request.headers["authorization"] == "Bearer expired-token":
            return httpx.Response(401)
        return httpx.Response(
            200,
            json=["https://czds-download-api.icann.org/czds/downloads/aaa.zone"],
        )

    client = CzdsClient(
        username="user",
        password="password",
        transport=httpx.MockTransport(handler),
    )
    client._token = "expired-token"  # pyright: ignore[reportPrivateUsage]

    catalogue = client.catalogue()

    assert [item.zone_name for item in catalogue] == ["aaa"]
    assert calls == [
        (CZDS_LINKS_URL, "Bearer expired-token"),
        (CZDS_AUTH_URL, None),
        (CZDS_LINKS_URL, "Bearer fresh-token"),
    ]


def test_czds_catalogue_does_not_retry_second_unauthorized_response() -> None:
    link_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal link_attempts
        if str(request.url) == CZDS_AUTH_URL:
            return httpx.Response(200, json={"accessToken": "fresh-token"})
        link_attempts += 1
        return httpx.Response(401)

    client = CzdsClient(
        username="user",
        password="password",
        transport=httpx.MockTransport(handler),
    )
    client._token = "expired-token"  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(httpx.HTTPStatusError):
        client.catalogue()

    assert link_attempts == 2


def test_czds_download_keeps_incomplete_spool_and_resumes_exact_range(
    tmp_path: Path,
) -> None:
    payload = b"0123456789"
    calls: list[str | None] = []
    progress: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_range = request.headers.get("range")
        calls.append(requested_range)
        headers = {"last-modified": "Thu, 10 Sep 2026 00:00:00 GMT"}
        if requested_range is None:
            return httpx.Response(
                200, headers=headers, stream=httpx.ByteStream(payload[:4])
            )
        assert requested_range == "bytes=4-"
        headers["content-range"] = "bytes 4-9/10"
        return httpx.Response(
            206, headers=headers, stream=httpx.ByteStream(payload[4:])
        )

    client = CzdsClient(
        username="not-used",
        password="not-used",
        transport=httpx.MockTransport(handler),
    )
    client._token = "not-used"  # pyright: ignore[reportPrivateUsage]
    link = CzdsZoneLink(
        zone_name="com",
        url="https://czds-download-api.icann.org/czds/downloads/com.zone",
        provider_revision="last-modified:Thu, 10 Sep 2026 00:00:00 GMT",
        content_length=len(payload),
    )
    destination = tmp_path / "com.zone"

    with pytest.raises(IncompleteDownloadError, match="received 4 of 10 bytes"):
        client.download(link, destination, progress=progress.append)

    assert destination.read_bytes() == payload[:4]

    digest, size, gzip_encoded = client.download(
        link, destination, progress=progress.append
    )

    assert calls == [None, "bytes=4-"]
    assert progress == [4, 10]
    assert destination.read_bytes() == payload
    assert digest == (
        "sha256:84d89877f0d4041efb6bf91a16f0248f2fd573e6af05c19f96bedb9f882f7882"
    )
    assert size == len(payload)
    assert gzip_encoded is False


def test_czds_download_rejects_short_range_response(tmp_path: Path) -> None:
    destination = tmp_path / "com.zone"
    destination.write_bytes(b"0123")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["range"] == "bytes=4-"
        return httpx.Response(
            206,
            headers={
                "last-modified": "Thu, 10 Sep 2026 00:00:00 GMT",
                "content-range": "bytes 4-9/10",
            },
            stream=httpx.ByteStream(b"45"),
        )

    client = CzdsClient(
        username="not-used",
        password="not-used",
        transport=httpx.MockTransport(handler),
    )
    client._token = "not-used"  # pyright: ignore[reportPrivateUsage]
    link = CzdsZoneLink(
        zone_name="com",
        url="https://czds-download-api.icann.org/czds/downloads/com.zone",
        provider_revision="last-modified:Thu, 10 Sep 2026 00:00:00 GMT",
        content_length=10,
    )

    with pytest.raises(IncompleteDownloadError, match="declared boundary"):
        client.download(link, destination)

    assert destination.read_bytes() == b"012345"
