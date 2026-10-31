from __future__ import annotations

import json
import logging

import httpx
import pytest

from base_screening.observability import JsonFormatter, measured_stage
from base_screening.triage import (
    GatewayFetcher,
    PermanentFetchError,
    research_attempt,
)


class RobotsFetcher(GatewayFetcher):
    def __init__(self) -> None:
        super().__init__(
            "http://gateway:8080",
            timeout_seconds=1,
            max_bytes=1024,
            robots_max_bytes=1024,
            user_agent="test",
        )
        self.robots_requests: list[str] = []
        self.content = b"User-agent: *\nDisallow: /private\n"

    def _fetch_through_gateway(  # pyright: ignore[reportPrivateUsage]
        self, url: str, max_bytes: int
    ) -> httpx.Response:
        del max_bytes
        robots = url.endswith("/robots.txt")
        if robots:
            self.robots_requests.append(url)
        return httpx.Response(
            206 if robots and len(self.content) >= 1024 else 200,
            content=self.content if robots else b"<p>Document</p>",
            request=httpx.Request("GET", url),
        )


def test_robots_cache_is_attempt_scoped_and_keeps_path_restrictions() -> None:
    fetcher = RobotsFetcher()
    fallback = RobotsFetcher()
    with research_attempt():
        fetcher.fetch("https://example.com/news")
        fallback.fetch("https://example.com/news/second")
        with pytest.raises(PermanentFetchError, match="ROBOTS_DISALLOWED"):
            fetcher.fetch("https://example.com/private")
        fetcher.fetch("https://other.example.com/news")
    assert fetcher.robots_requests == [
        "https://example.com/robots.txt",
        "https://other.example.com/robots.txt",
    ]
    assert fallback.robots_requests == []
    fetcher.content = b"User-agent: *\nDisallow: /\n"
    with (
        research_attempt(),
        pytest.raises(PermanentFetchError, match="ROBOTS_DISALLOWED"),
    ):
        fetcher.fetch("https://example.com/news")
    assert len(fetcher.robots_requests) == 3


def test_incomplete_robots_is_never_cached_as_permission() -> None:
    fetcher = RobotsFetcher()
    fetcher.content = b"x" * 1024
    with research_attempt():
        for _ in range(2):
            with pytest.raises(PermanentFetchError, match="ROBOTS_INCOMPLETE"):
                fetcher.fetch("https://example.com/news")
    assert len(fetcher.robots_requests) == 2


def test_stage_duration_survives_json_without_error_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    @measured_stage("test.stage")
    def fail() -> None:
        raise ValueError("secret URL payload")

    with caplog.at_level(logging.INFO), pytest.raises(ValueError):
        fail()
    document = json.loads(JsonFormatter().format(caplog.records[-1]))
    assert document["stage"] == "test.stage"
    assert document["duration_ms"] >= 0
    assert document["outcome"] == "FAILED"
    assert "secret" not in json.dumps(document)
