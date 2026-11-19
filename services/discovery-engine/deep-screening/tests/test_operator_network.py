"""Public configuration, replay and probe routing; no live TLS/SQL admission."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from deep_screening import operator_network as network
from deep_screening import status_publisher as publisher

ROOT = Path(__file__).resolve().parents[1]


def rendered(api_url: str = "https://deep-api.node.test:18187") -> dict[str, bytes]:
    return network.render_configuration(
        api_url,
        ROOT / "observability",
        ROOT / "ui/nginx.conf",
        api_server_name=None,
        ui_url="https://deep-ui.node.test:18089",
        identity_url="https://identity.node.test:18443",
        platform_ui_url="https://shell.node.test:18082",
        delivery_url="https://delivery.node.test:14318",
    )


@pytest.mark.parametrize(
    "value",
    [
        "http://deep-api.test",
        "https://user:password@deep-api.test",
        "https://deep-api.test/path",
        "https://deep-api.test?",
        "https://deep-api.test#",
        "https://deep-api.test:",
        "https://deep-api.test:0",
        "https://deep-api.test:65536",
        "https://deep-api.test\n",
        "https://a\\b",
        "https://127.1",
        "https://[fe80::1%25en0]",
    ],
)
def test_endpoint_is_unambiguous_https_origin(value: str) -> None:
    with pytest.raises(ValueError):
        network.https_origin(value)


def test_ui_and_scrape_share_explicit_endpoint_and_verified_name() -> None:
    files = rendered()
    nginx = files["ui/default.conf"].decode()
    assert 'set $owner "https://deep-api.node.test:18187";' in nginx
    assert "rewrite ^/api/(.*)$ /$1 break;" in nginx
    assert "proxy_pass $owner;" in nginx
    assert "proxy_pass $owner/readyz;" in nginx
    assert (
        "proxy_ssl_verify on;" in nginx
        and "proxy_ssl_name deep-api.node.test;" in nginx
    )
    assert "listen 8443 ssl;" in nginx and "client_max_body_size 1m;" in nginx
    assert "=503 @not_ready;" in nginx
    assert "__KEYCLOAK_ORIGIN__" not in nginx and "__PLATFORM_UI_ORIGIN__" not in nginx
    assert "https://identity.node.test:18443" in nginx
    scrape = files["sender/prometheus.yml"].decode()
    assert 'targets: ["deep-api.node.test:18187"]' in scrape
    assert "scheme: https" in scrape and 'server_name: "deep-api.node.test"' in scrape
    assert "ca_file: /run/secrets/operator-trust/api-ca.crt" in scrape
    assert "https://localhost:4318/api/v1/write" in scrape
    sender = files["sender/sender.network.json"].decode()
    assert "https://delivery.node.test:14318/v1/logs" in sender
    assert '"journal": "/var/lib/delivery"' in sender
    assert files["sender/rules.yml"] == (ROOT / "observability/rules.yml").read_bytes()


def test_ip_route_requires_explicit_dns_identity() -> None:
    with pytest.raises(ValueError, match="DNS_IDENTITY_REQUIRED"):
        rendered("https://192.0.2.10:18187")
    files = network.render_configuration(
        "https://192.0.2.10:18187",
        ROOT / "observability",
        ROOT / "ui/nginx.conf",
        api_server_name="deep-api.node.test",
        ui_url="https://deep-ui.node.test",
        identity_url="https://identity.node.test",
        platform_ui_url="https://shell.node.test",
        delivery_url="https://delivery.node.test",
    )
    assert b'"https://192.0.2.10:18187"' in files["ui/default.conf"]
    assert b"proxy_ssl_name deep-api.node.test;" in files["ui/default.conf"]


def test_configuration_replay_refuses_drift_before_overwriting(tmp_path: Path) -> None:
    files = rendered()
    root = tmp_path / "configuration"
    previous = os.umask(0o077)
    try:
        network.write_configuration(files, root)
    finally:
        os.umask(previous)
    network.write_configuration(files, root)
    assert (root / "ui").stat().st_mode & 0o777 == 0o755
    changed = {**files, "sender/rules.yml": b"unapproved replacement"}
    with pytest.raises(ValueError, match="CONFIGURATION_CHANGED"):
        network.write_configuration(changed, root)
    assert all((root / name).read_bytes() == body for name, body in files.items())


@pytest.mark.parametrize("kind", ["partial", "symlink", "extra"])
def test_unowned_or_incomplete_output_is_not_filled(tmp_path: Path, kind: str) -> None:
    files = rendered()
    root = tmp_path / "configuration"
    if kind == "symlink":
        target = tmp_path / "other"
        target.mkdir()
        root.symlink_to(target, target_is_directory=True)
    elif kind == "partial":
        root.mkdir()
    else:
        network.write_configuration(files, root)
        (root / "extra").write_bytes(b"foreign")
    with pytest.raises(ValueError, match="CONFIGURATION_CHANGED"):
        network.write_configuration(files, root)


def test_operator_render_requires_only_stdlib(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            str(ROOT / "src/deep_screening/operator_network.py"),
            "--api-url",
            "https://deep-api.node.test:18187",
            "--ui-url",
            "https://deep-ui.node.test:18089",
            "--identity-url",
            "https://identity.node.test:18443",
            "--platform-ui-url",
            "https://shell.node.test:18082",
            "--delivery-url",
            "https://delivery.node.test:14318",
            "--observability",
            str(ROOT / "observability"),
            "--ui-template",
            str(ROOT / "ui/nginx.conf"),
            "--output",
            str(tmp_path / "configuration"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "configuration/ui/default.conf").is_file()


def test_remote_probe_and_model_use_one_verified_api_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_ENVIRONMENT", "production")
    monkeypatch.setenv(
        publisher.PREFIX + "API_PROBE_URL", "https://deep-api.node.test:18187/readyz"
    )
    monkeypatch.setenv(publisher.PREFIX + "API_PROBE_CA_FILE", "/public/own-api-ca.crt")
    fetch = Mock(
        side_effect=[
            (200, b'{"status":"ready"}'),
            (200, b'{"owner":"deep-screening","state":"OFFLINE"}'),
        ]
    )
    monkeypatch.setattr(publisher, "_fetch", fetch)
    assert publisher.http_probe("API", "/readyz", b'{"status":"ready"}', 2) == "ONLINE"
    assert publisher.model_state(2) == "OFFLINE"
    assert fetch.call_args_list[0].args == (
        "https://deep-api.node.test:18187/readyz",
        2,
        "/public/own-api-ca.crt",
    )
    assert fetch.call_args_list[1].args == (
        "https://deep-api.node.test:18187/internal/modelz",
        2,
        "/public/own-api-ca.crt",
    )


def test_partial_network_probe_cannot_select_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_ENVIRONMENT", "local")
    monkeypatch.setenv(
        publisher.PREFIX + "API_PROBE_URL", "https://deep-api.node.test/readyz"
    )
    monkeypatch.delenv(publisher.PREFIX + "API_PROBE_CA_FILE", raising=False)
    with pytest.raises(ValueError, match="HTTPS_REQUIRED"):
        publisher.probe_endpoint("API", "/readyz")
