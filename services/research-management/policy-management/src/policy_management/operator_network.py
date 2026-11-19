"""Owned operator transport configuration; never an identity issuer."""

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
    """Accept an explicit HTTPS origin safe in both Nginx and YAML configuration."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
        valid_host = False
        try:
            ipaddress.ip_address(host)
            valid_host = True
        except ValueError:
            valid_host = (
                bool(host)
                and len(host) <= 253
                and all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                )
            )
        if (
            parsed.scheme != "https"
            or not valid_host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not value.isascii()
            or any(character.isspace() for character in value)
            or port == 0
        ):
            raise ValueError
    except ValueError:
        raise ValueError("PMS_OPERATOR_HTTPS_ORIGIN_REQUIRED") from None
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return "https://" + authority, host


def api_tls_files() -> tuple[str | None, str | None]:
    """Keep explicit local HTTP compatibility and require TLS everywhere else."""
    certificate = os.environ.get("AELEV_PMS_API_TLS_CERT_FILE", "").strip()
    key = os.environ.get("AELEV_PMS_API_TLS_KEY_FILE", "").strip()
    if (
        not certificate
        and not key
        and os.environ.get("AELEV_PMS_ENVIRONMENT") == "local"
    ):
        return None, None
    if not certificate or not key:
        raise ValueError("PMS_API_TLS_REQUIRED")
    for filename in (certificate, key):
        info = Path(filename).lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("PMS_API_TLS_REGULAR_FILE_REQUIRED")
    # A dedicated declared group may read this server key, as for the owner UI.
    # Kafka and PostgreSQL retain their stricter, separate 0600 key contracts.
    if stat.S_IMODE(Path(key).stat().st_mode) not in {0o600, 0o640}:
        raise ValueError("PMS_API_TLS_KEY_EXPOSED")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key, password=lambda: "")
    return certificate, key


def render_configuration(
    api_url: str,
    observability: Path,
    *,
    api_server_name: str | None = None,
    delivery_url: str | None = None,
) -> dict[str, bytes]:
    """Render owned upstream/scrape and an explicitly selected sender route."""
    origin, hostname = https_origin(api_url)
    server_name = hostname
    if api_server_name is not None:
        _, server_name = https_origin("https://" + api_server_name)
        if server_name != api_server_name.lower():
            raise ValueError("PMS_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    try:
        ipaddress.ip_address(server_name)
    except ValueError:
        pass
    else:
        # Nginx 1.29.0 checks a DNS identity with X509_check_host, not IP SAN.
        raise ValueError("PMS_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    snippet = (
        f"proxy_pass {origin};\n"
        "proxy_ssl_verify on;\n"
        "proxy_ssl_verify_depth 4;\n"
        "proxy_ssl_trusted_certificate /run/secrets/operator-trust/api-ca.crt;\n"
        "proxy_ssl_server_name on;\n"
        f"proxy_ssl_name {server_name};\n"
        "proxy_ssl_protocols TLSv1.2 TLSv1.3;\n"
    )
    original = (observability / "prometheus.yml").read_text(encoding="utf-8")
    old = "    scheme: http\n    static_configs:\n      - targets: [api:8080]\n"
    if original.count(old) != 1:
        raise ValueError("PMS_OPERATOR_SCRAPE_TEMPLATE_CHANGED")
    authority = origin.removeprefix("https://")
    new = (
        "    scheme: https\n"
        "    follow_redirects: false\n"
        "    tls_config:\n"
        "      ca_file: /run/secrets/operator-trust/api-ca.crt\n"
        "      min_version: TLS12\n"
        f"      server_name: {json.dumps(server_name)}\n"
        "    static_configs:\n"
        f"      - targets: [{json.dumps(authority)}]\n"
    )
    files = {
        "api-proxy.conf": snippet.encode(),
        "prometheus.yml": original.replace(old, new).encode(),
    }
    if delivery_url is not None:
        delivery, _ = https_origin(delivery_url)
        decoded: object = json.loads((observability / "sender.local.json").read_text())
        if not isinstance(decoded, dict):
            raise ValueError("PMS_OPERATOR_SENDER_TEMPLATE_CHANGED")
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
            raise ValueError("PMS_OPERATOR_SENDER_TEMPLATE_CHANGED")
        sender["destinations"] = {kind: delivery + path for kind, path in paths.items()}
        files["sender.network.json"] = (json.dumps(sender, indent=2) + "\n").encode()
        files["rules.yml"] = (observability / "rules.yml").read_bytes()
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--api-server-name")
    parser.add_argument("--delivery-url")
    parser.add_argument("--observability", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    files = render_configuration(
        args.api_url,
        args.observability,
        api_server_name=args.api_server_name,
        delivery_url=args.delivery_url,
    )
    output: Path = args.output
    output.mkdir(parents=True, exist_ok=True)
    # An existing public configuration is accepted only byte-for-byte. An address
    # change needs a new explicit directory, never a silent overwrite on replay.
    for name, content in files.items():
        path = output / name
        if path.exists() and (path.is_symlink() or path.read_bytes() != content):
            raise ValueError("PMS_OPERATOR_CONFIGURATION_CHANGED")
    for name, content in files.items():
        path = output / name
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(content)
            path.chmod(0o644)
    print(json.dumps({"owner": "policy-management", "files": sorted(files)}))


if __name__ == "__main__":
    main()
