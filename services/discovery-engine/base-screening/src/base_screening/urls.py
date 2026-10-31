from __future__ import annotations

import ipaddress
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain_hostname(value: str) -> str | None:
    candidate = value.rstrip(".").lower()
    try:
        candidate = candidate.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if len(candidate) > 253 or "." not in candidate:
        return None
    labels = candidate.split(".")
    if any(not _DNS_LABEL.fullmatch(label) for label in labels):
        return None
    final_label = labels[-1]
    if not (final_label.isalpha() or final_label.startswith("xn--")):
        return None
    return candidate


def normalize_public_url(value: str) -> str | None:
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return None
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return None
    hostname = normalize_domain_hostname(hostname)
    if hostname is None:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if parsed.username or parsed.password:
        return None
    scheme = parsed.scheme.lower()
    netloc = hostname
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{hostname}:{port}"
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
        ),
        doseq=True,
    )
    return urlunsplit((scheme, netloc, parsed.path or "/", query, ""))
