"""Prepare owner-local routed operator configuration without issuing identities."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import ssl
import stat
from pathlib import Path
from urllib.parse import urlsplit


def https_origin(value: str) -> tuple[str, str]:
    """Validate a literal HTTPS origin before rendering public configuration."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
        try:
            ipaddress.ip_address(host)
            valid = "%" not in host
        except ValueError:
            valid = (
                bool(host)
                and len(host) <= 253
                and all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                )
            )
        if (
            parsed.scheme != "https"
            or not valid
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not value.isascii()
            or any(character.isspace() for character in value)
            or port == 0
            or parsed.netloc.endswith(":")
        ):
            raise ValueError
    except ValueError:
        raise ValueError("ASC_OPERATOR_HTTPS_ORIGIN_REQUIRED") from None
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return "https://" + authority, host


def api_tls_files() -> tuple[str | None, str | None]:
    """Require a real certificate/key outside the explicit limited local mode."""
    certificate = os.environ.get("AELEV_ASC_API_TLS_CERT_FILE", "").strip()
    key = os.environ.get("AELEV_ASC_API_TLS_KEY_FILE", "").strip()
    if (
        not certificate
        and not key
        and os.environ.get("AELEV_ASC_ENVIRONMENT") == "local"
    ):
        return None, None
    if not certificate or not key:
        raise ValueError("ASC_API_TLS_REQUIRED")
    for name in (certificate, key):
        if not stat.S_ISREG(Path(name).lstat().st_mode):
            raise ValueError("ASC_API_TLS_REGULAR_FILE_REQUIRED")
    if stat.S_IMODE(Path(key).stat().st_mode) not in {0o600, 0o640}:
        raise ValueError("ASC_API_TLS_KEY_EXPOSED")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key, password=lambda: "")
    return certificate, key


def replace_once(original: str, old: str, new: str) -> str:
    """Refuse template drift instead of guessing how a changed owner file works."""
    if original.count(old) != 1:
        raise ValueError("ASC_OPERATOR_TEMPLATE_CHANGED")
    return original.replace(old, new)


def render_configuration(
    api_url: str,
    delivery_url: str,
    observability: Path,
    *,
    api_server_name: str | None = None,
) -> dict[str, bytes]:
    """Change only public transport addresses; preserve sender durability settings."""
    origin, hostname = https_origin(api_url)
    delivery, _ = https_origin(delivery_url)
    server_name = hostname
    if api_server_name is not None:
        _, server_name = https_origin("https://" + api_server_name)
        if server_name != api_server_name.lower():
            raise ValueError("ASC_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    try:
        ipaddress.ip_address(server_name)
    except ValueError:
        pass
    else:
        raise ValueError("ASC_OPERATOR_API_DNS_IDENTITY_REQUIRED")
    proxy = (
        f"proxy_pass {origin};\n"
        "proxy_ssl_verify on;\nproxy_ssl_verify_depth 4;\n"
        "proxy_ssl_trusted_certificate /run/secrets/operator-trust/api-ca.crt;\n"
        "proxy_ssl_server_name on;\n"
        f"proxy_ssl_name {server_name};\n"
        "proxy_ssl_protocols TLSv1.2 TLSv1.3;\n"
    )
    listener = (
        "listen 8080;\nlisten 8443 ssl;\n"
        "ssl_certificate /run/secrets/ui/server.crt;\n"
        "ssl_certificate_key /run/secrets/ui/server.key;\n"
        "ssl_protocols TLSv1.2 TLSv1.3;\n"
    )
    prometheus = replace_once(
        (observability / "prometheus.yml").read_text(encoding="utf-8"),
        "    scheme: http\n    static_configs:\n      - targets: [api:8080]\n",
        "    scheme: https\n    follow_redirects: false\n    tls_config:\n"
        "      ca_file: /run/secrets/operator-trust/api-ca.crt\n"
        "      min_version: TLS12\n"
        f"      server_name: {json.dumps(server_name)}\n"
        "    static_configs:\n"
        f"      - targets: [{json.dumps(origin.removeprefix('https://'))}]\n",
    )
    paths = {
        "logs": "/v1/logs",
        "traces": "/v1/traces",
        "metrics": "/api/v1/write",
        "otlp_metrics": "/v1/metrics",
    }
    sender = json.loads((observability / "sender.local.json").read_text())
    if sender.get("destinations") != {
        kind: "https://delivery:4318" + path for kind, path in paths.items()
    }:
        raise ValueError("ASC_OPERATOR_TEMPLATE_CHANGED")
    sender["destinations"] = {kind: delivery + path for kind, path in paths.items()}
    return {
        "api-proxy.conf": proxy.encode(),
        "ui-listener.conf": listener.encode(),
        "prometheus.yml": prometheus.encode(),
        "sender.local.json": (json.dumps(sender, indent=2) + "\n").encode(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--api-server-name")
    parser.add_argument("--delivery-url", required=True)
    parser.add_argument("--observability", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    files = render_configuration(
        args.api_url,
        args.delivery_url,
        args.observability,
        api_server_name=args.api_server_name,
    )
    output: Path = args.output
    if output.is_symlink():
        raise ValueError("ASC_OPERATOR_CONFIGURATION_DIRECTORY_REQUIRED")
    output.mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        path = output / name
        if path.is_symlink() or path.exists() and path.read_bytes() != value:
            raise ValueError("ASC_OPERATOR_CONFIGURATION_CHANGED")
    for name, value in files.items():
        path = output / name
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(value)
            path.chmod(0o644)
    print(json.dumps({"owner": "advance-screening", "files": sorted(files)}))


if __name__ == "__main__":
    main()
