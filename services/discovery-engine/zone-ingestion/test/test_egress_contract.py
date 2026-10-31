"""Canonical range downloads must never be advertised as bounded prefixes."""

from __future__ import annotations

import json
from typing import cast

import httpx
import pytest

from zone_ingestion.egress import GatewayConnection, GatewayTransport


def test_canonical_range_preserves_credentials_and_disallows_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    def relay(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            206,
            headers={
                "X-AELEV-Egress-Result": "ALLOWED",
                "Content-Range": "bytes 5-7/8",
            },
            stream=httpx.ByteStream(b"end"),
        )

    def client(self: GatewayConnection) -> httpx.Client:
        del self
        return httpx.Client(transport=httpx.MockTransport(relay))

    monkeypatch.setattr(GatewayConnection, "client", client)
    transport = GatewayTransport(
        connection=GatewayConnection(
            "https://gateway.example.test", "ca.pem", "client.pem", "client.key", 5
        ),
        max_response_bytes=1000,
    )
    with httpx.Client(transport=transport) as caller:
        response = caller.get(
            "https://download.example.org/file",
            headers={"Range": "bytes=5-", "Authorization": "opaque-unit-test-input"},
        )
        assert response.status_code == 206 and response.content == b"end"
    assert captured[0]["truncate"] is False
    forwarded = cast(dict[str, str], captured[0]["headers"])
    assert forwarded["range"] == "bytes=5-"
    assert forwarded["authorization"] == "opaque-unit-test-input"
