"""Pure validation and canonical identifiers for the Discovery scope."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from typing import cast
from urllib.parse import unquote, urlsplit, urlunsplit

MODES = frozenset({"INTERNET", "USER_LIST", "INTERNET_AND_USER_LIST"})
HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


def encode(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def digest(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def validate_mode(value: object) -> str:
    if not isinstance(value, str) or value not in MODES:
        raise ValueError("DSC_MODE_INVALID")
    return value


def normalize_target(value: object) -> str:
    """Normalize one public HTTP(S) research target without widening its path."""
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ValueError("DSC_SITE_INVALID")
    raw = value.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise ValueError("DSC_SITE_INVALID") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("DSC_SITE_INVALID")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ValueError("DSC_SITE_IP_LITERAL_FORBIDDEN")
    try:
        host = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("DSC_SITE_INVALID") from error
    labels = host.split(".")
    if (
        len(labels) < 2
        or len(host) > 253
        or any(not HOST_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("DSC_SITE_INVALID")
    if (parsed.scheme == "https" and port == 443) or (
        parsed.scheme == "http" and port == 80
    ):
        port = None
    authority = host if port is None else f"{host}:{port}"
    path = parsed.path or "/"
    if any(segment in {".", ".."} for segment in unquote(path).split("/")):
        raise ValueError("DSC_SITE_INVALID")
    return urlunsplit((parsed.scheme, authority, path, "", ""))


def origin_url(target_url: str) -> str:
    """Return the technical same-origin boundary of a normalized target."""
    parsed = urlsplit(target_url)
    return urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


def normalize_site(value: object) -> str:
    """Compatibility alias for callers migrated from domain-only scope."""
    return normalize_target(value)


def normalize_sites(values: object) -> tuple[str, ...]:
    if not isinstance(values, list):
        raise ValueError("DSC_SITE_LIST_INVALID")
    items = cast(list[object], values)
    if len(items) > 100_000:
        raise ValueError("DSC_SITE_LIST_INVALID")
    normalized = tuple(sorted({normalize_target(value) for value in items}))
    return normalized


def site_id(site_url: str) -> str:
    return digest(origin_url(site_url).encode())


def target_id(target_url: str) -> str:
    return digest(target_url.encode())


def list_digest(sites: tuple[str, ...]) -> str:
    return digest(encode(list(sites)))


def entry_id(site_url: str) -> str:
    return "user-research-target-entry:" + target_id(site_url)[7:]


def admission_id(site_url: str, version: int) -> str:
    return "user-research-target-admission:" + digest(
        f"{version}\0{site_url}".encode()
    )[7:]
