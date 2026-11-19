"""Owner API transport inputs; never an issuer or another service's key loader."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import ssl
import stat
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit


def https_origin(value: str) -> tuple[str, str]:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or "?" in value
        or "#" in value
        or "\\" in value
        or "%" in host
        or parsed.netloc.endswith(":")
        or not value.isascii()
        or any(ord(char) < 33 or ord(char) == 127 for char in value)
    ):
        raise ValueError("DSS_OPERATOR_HTTPS_ORIGIN_REQUIRED")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (
            len(host) > 253
            or re.fullmatch(r"[0-9.]+", host)
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            )
        ):
            raise ValueError("DSS_OPERATOR_HTTPS_ORIGIN_REQUIRED") from None
    port = parsed.port
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("DSS_OPERATOR_HTTPS_ORIGIN_REQUIRED")
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += ":" + str(port)
    return "https://" + authority, host


def api_tls_files() -> tuple[str | None, str | None]:
    certificate = os.environ.get("AELEV_DSS_API_TLS_CERT_FILE", "").strip()
    key = os.environ.get("AELEV_DSS_API_TLS_KEY_FILE", "").strip()
    if (
        not certificate
        and not key
        and os.environ.get("AELEV_DSS_ENVIRONMENT") == "local"
    ):
        return None, None
    if not certificate or not key:
        raise ValueError("DSS_API_TLS_REQUIRED")
    for filename in (certificate, key):
        if not stat.S_ISREG(Path(filename).lstat().st_mode):
            raise ValueError("DSS_API_TLS_REGULAR_FILE_REQUIRED")
    if stat.S_IMODE(Path(key).stat().st_mode) != 0o600:
        raise ValueError("DSS_API_TLS_KEY_EXPOSED")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key, password=lambda: "")
    return certificate, key


def render_configuration(
    api_url: str,
    observability: Path,
    ui_template: Path,
    *,
    api_server_name: str | None,
    ui_url: str,
    identity_url: str,
    platform_ui_url: str,
    delivery_url: str,
) -> dict[str, bytes]:
    origin, host = https_origin(api_url)
    name = host
    if api_server_name is not None:
        _, name = https_origin("https://" + api_server_name)
        if name != api_server_name.lower():
            raise ValueError("DSS_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        raise ValueError("DSS_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    https_origin(ui_url)
    identity, _ = https_origin(identity_url)
    platform, _ = https_origin(platform_ui_url)
    delivery, _ = https_origin(delivery_url)
    tls = (
        "        proxy_ssl_verify on;\n"
        "        proxy_ssl_verify_depth 4;\n"
        "        proxy_ssl_trusted_certificate "
        "/run/secrets/operator-trust/api-ca.crt;\n"
        "        proxy_ssl_server_name on;\n"
        f"        proxy_ssl_name {name};\n"
        "        proxy_ssl_protocols TLSv1.2 TLSv1.3;\n"
    )
    nginx = ui_template.read_text()
    legacy_ready = (
        "    location = /readyz {\n"
        "        access_log off;\n"
        "        default_type application/json;\n"
        '        return 200 \'{"status":"ready"}\';\n'
        "    }\n"
    )
    if nginx.count(legacy_ready) != 1:
        raise ValueError("DSS_OPERATOR_UI_TEMPLATE_CHANGED")
    nginx = nginx.replace(legacy_ready, "")
    replacements = {
        "    listen 8080;": (
            "    listen 8443 ssl;\n"
            "    ssl_certificate /run/secrets/ui/server.crt;\n"
            "    ssl_certificate_key /run/secrets/ui/server.key;\n"
            "    ssl_protocols TLSv1.2 TLSv1.3;\n"
            "    client_max_body_size 1m;\n"
            f'    set $owner "{origin}";'
        ),
        "    resolver 127.0.0.11 ipv6=off valid=10s;": (
            "    resolver 127.0.0.11 valid=10s;\n    resolver_timeout 2s;"
        ),
        "        set $owner http://deep-screening-api:8080;\n": "",
        "        proxy_pass $owner;": "        proxy_pass $owner;\n" + tls.rstrip(),
        "    location /api/ {": (
            "    location = /readyz {\n"
            "        proxy_pass $owner/readyz;\n"
            + tls
            + "        proxy_connect_timeout 2s;\n"
            "        proxy_read_timeout 5s;\n"
            "        proxy_intercept_errors on;\n"
            "        error_page 400 401 403 404 405 500 502 503 504 =503 @not_ready;\n"
            "    }\n"
            "    location @not_ready {\n        default_type application/json;\n"
            '        return 503 \'{"status":"not-ready"}\';\n    }\n'
            "    location /api/ {"
        ),
    }
    for old, new in replacements.items():
        if nginx.count(old) != 1:
            raise ValueError("DSS_OPERATOR_UI_TEMPLATE_CHANGED")
        nginx = nginx.replace(old, new)
    nginx = nginx.replace("__KEYCLOAK_ORIGIN__", identity).replace(
        "__PLATFORM_UI_ORIGIN__", platform
    )
    original = (observability / "prometheus.yml").read_text()
    old = "    scheme: http\n    static_configs:\n      - targets: [api:8080]\n"
    if original.count(old) != 1:
        raise ValueError("DSS_OPERATOR_SCRAPE_TEMPLATE_CHANGED")
    replacement = (
        "    scheme: https\n    follow_redirects: false\n"
        "    tls_config:\n      ca_file: /run/secrets/operator-trust/api-ca.crt\n"
        "      min_version: TLS12\n"
        f"      server_name: {json.dumps(name)}\n"
        f"    static_configs:\n      - targets: [{json.dumps(origin.removeprefix('https://'))}]\n"
    )
    decoded: object = json.loads((observability / "sender.local.json").read_text())
    if not isinstance(decoded, dict):
        raise ValueError("DSS_OPERATOR_SENDER_TEMPLATE_CHANGED")
    sender = cast(dict[str, object], decoded)
    paths = {
        "logs": "/v1/logs",
        "traces": "/v1/traces",
        "metrics": "/api/v1/write",
        "otlp_metrics": "/v1/metrics",
    }
    destinations = sender.get("destinations")
    if not isinstance(destinations, dict) or set(
        cast(dict[str, object], destinations)
    ) != set(paths):
        raise ValueError("DSS_OPERATOR_SENDER_TEMPLATE_CHANGED")
    sender["destinations"] = {kind: delivery + path for kind, path in paths.items()}
    return {
        "ui/default.conf": nginx.encode(),
        "sender/prometheus.yml": original.replace(old, replacement).encode(),
        "sender/sender.network.json": (json.dumps(sender, indent=2) + "\n").encode(),
        "sender/rules.yml": (observability / "rules.yml").read_bytes(),
    }


def write_configuration(files: dict[str, bytes], output: Path) -> None:
    if output.exists() or output.is_symlink():
        if output.is_symlink() or not output.is_dir():
            raise ValueError("DSS_OPERATOR_CONFIGURATION_CHANGED")
        entries = list(output.rglob("*"))
        actual = {str(path.relative_to(output)) for path in entries if path.is_file()}
        if any(path.is_symlink() for path in entries) or actual != set(files):
            raise ValueError("DSS_OPERATOR_CONFIGURATION_CHANGED")
        if any((output / name).read_bytes() != body for name, body in files.items()):
            raise ValueError("DSS_OPERATOR_CONFIGURATION_CHANGED")
        return
    output.mkdir(parents=True)
    output.chmod(0o755)
    for name, body in files.items():
        path = output / name
        path.parent.mkdir(exist_ok=True)
        path.parent.chmod(0o755)
        with path.open("xb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o644)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--api-server-name")
    parser.add_argument("--ui-url", required=True)
    parser.add_argument("--identity-url", required=True)
    parser.add_argument("--platform-ui-url", required=True)
    parser.add_argument("--delivery-url", required=True)
    parser.add_argument("--observability", type=Path, required=True)
    parser.add_argument("--ui-template", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    files = render_configuration(
        args.api_url,
        args.observability,
        args.ui_template,
        api_server_name=args.api_server_name,
        ui_url=args.ui_url,
        identity_url=args.identity_url,
        platform_ui_url=args.platform_ui_url,
        delivery_url=args.delivery_url,
    )
    write_configuration(files, args.output)


if __name__ == "__main__":
    main()
