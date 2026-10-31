from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from base_screening.egress import GatewayConnection
from base_screening.triage import GatewayError, GatewayFetcher


def _reloadable_fetcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[GatewayFetcher, Path, list[httpx.Client], list[str]]:
    ca, cert, key = (tmp_path / name for name in ("ca", "certificate", "key"))
    for path in (ca, cert, key):
        path.write_text("unit-test-placeholder", encoding="utf-8")
    clients: list[httpx.Client] = []
    sent: list[str] = []

    def client(
        self: GatewayConnection, *, transport: httpx.BaseTransport | None = None
    ) -> httpx.Client:
        generation = cert.read_text(encoding="utf-8")

        def respond(request: httpx.Request) -> httpx.Response:
            sent.append(generation)
            url = json.loads(request.content)["url"]
            return httpx.Response(
                200,
                headers={
                    "x-aelev-egress-result": "ALLOWED",
                    "content-type": "text/plain",
                },
                text=(
                    "User-agent: *\nAllow: /\n"
                    if url.endswith("robots.txt")
                    else "Public research information"
                ),
            )

        result = httpx.Client(transport=httpx.MockTransport(respond))
        clients.append(result)
        return result

    monkeypatch.setattr(GatewayConnection, "client", client)
    connection = GatewayConnection(
        "https://gateway.invalid", str(ca), str(cert), str(key), 1
    )
    fetcher = GatewayFetcher(
        connection,
        timeout_seconds=1,
        max_bytes=1024,
        robots_max_bytes=1024,
        user_agent="AELEV-Test/1.0",
    )
    return fetcher, cert, clients, sent


def test_atomic_identity_replacement_reloads_only_the_changed_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetcher, cert, clients, sent = _reloadable_fetcher(monkeypatch, tmp_path)
    try:
        fetcher.fetch("https://example.gov/")
        fetcher.fetch("https://example.gov/")
        assert len(clients) == 1
        replacement = tmp_path / "next-certificate"
        replacement.write_text("renewed-public-certificate", encoding="utf-8")
        replacement.replace(cert)
        previous_requests = len(sent)
        fetcher.fetch("https://example.gov/")
        assert len(clients) == 2 and clients[0].is_closed
        assert sent[previous_requests:] and all(
            value == "renewed-public-certificate" for value in sent[previous_requests:]
        )
    finally:
        fetcher.close()
    assert all(client.is_closed for client in clients)


@pytest.mark.parametrize("problem", ["missing", "invalid"])
def test_unavailable_rotated_identity_never_falls_back_to_cached_tls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, problem: str
) -> None:
    fetcher, cert, clients, sent = _reloadable_fetcher(monkeypatch, tmp_path)
    try:
        fetcher.fetch("https://example.gov/")
        count = len(sent)
        if problem == "missing":
            cert.unlink()
        else:
            cert.write_text("invalid-replacement", encoding="utf-8")

            def invalid(
                self: GatewayConnection, *, transport: httpx.BaseTransport | None = None
            ) -> httpx.Client:
                raise ValueError("invalid test identity")

            monkeypatch.setattr(GatewayConnection, "client", invalid)
        with pytest.raises(GatewayError, match="EGRESS_GATEWAY_UNAVAILABLE"):
            fetcher.fetch("https://example.gov/")
        assert len(sent) == count and len(clients) == 1
    finally:
        fetcher.close()


def test_identity_change_during_tls_preparation_discards_candidate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetcher, cert, clients, sent = _reloadable_fetcher(monkeypatch, tmp_path)

    def racing(
        self: GatewayConnection, *, transport: httpx.BaseTransport | None = None
    ) -> httpx.Client:
        replacement = tmp_path / "racing-certificate"
        replacement.write_text(str(len(clients)), encoding="utf-8")
        replacement.replace(cert)
        candidate = httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200))
        )
        clients.append(candidate)
        return candidate

    monkeypatch.setattr(GatewayConnection, "client", racing)
    try:
        with pytest.raises(GatewayError, match="EGRESS_GATEWAY_UNAVAILABLE"):
            fetcher.fetch("https://example.gov/")
        assert clients and all(client.is_closed for client in clients)
        assert not sent
    finally:
        fetcher.close()


def test_local_gateway_also_requires_mtls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_URL", "http://egress:8080")

    with pytest.raises(RuntimeError, match="requires mutual TLS"):
        GatewayConnection.from_env(timeout_seconds=12.0)


def test_production_gateway_requires_https_and_mtls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_URL", "http://egress:8080")

    with pytest.raises(RuntimeError, match="requires mutual TLS"):
        GatewayConnection.from_env(timeout_seconds=12.0)


def test_production_gateway_accepts_complete_mtls_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_URL", "https://crawler-egress:8080")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_CA_PATH", "/identity/ca.pem")
    monkeypatch.setenv("AELEV_BSS_EGRESS_CLIENT_CERT_PATH", "/identity/tls.crt")
    monkeypatch.setenv("AELEV_BSS_EGRESS_CLIENT_KEY_PATH", "/identity/tls.key")

    connection = GatewayConnection.from_env(timeout_seconds=12.0)

    assert connection.url == "https://crawler-egress:8080"
    assert connection.ca_path == "/identity/ca.pem"
    assert connection.client_cert_path == "/identity/tls.crt"
    assert connection.client_key_path == "/identity/tls.key"


def test_gateway_rejects_partial_client_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_URL", "https://egress:8080")
    monkeypatch.setenv("AELEV_BSS_EGRESS_CLIENT_CERT_PATH", "/identity/tls.crt")

    with pytest.raises(RuntimeError, match="configuration is incomplete"):
        GatewayConnection.from_env(timeout_seconds=12.0)


@pytest.mark.parametrize(
    "url",
    (
        "https://user:secret@egress:8080",
        "https://egress:8080/v1/fetch",
        "https://egress:8080?mode=unsafe",
    ),
)
def test_gateway_rejects_ambiguous_url(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_BSS_EGRESS_GATEWAY_URL", url)

    with pytest.raises(RuntimeError, match="URL is invalid"):
        GatewayConnection.from_env(timeout_seconds=12.0)
