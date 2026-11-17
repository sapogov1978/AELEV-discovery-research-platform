"""Bounded operator probes; no discovery, redirects, domain calls or credentials in logs."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import sys
from typing import Any, NoReturn, cast
from urllib.parse import urlsplit

PATHS = {"/readyz", "/healthz", "/api/health", "/-/ready", "/health/ready", "/health"}
LIMIT = 16384


class ReadinessError(ValueError):
    pass


def require(value: bool, code: str) -> None:
    if not value:
        raise ReadinessError(code)


def pinned_file(value: Any) -> Path:
    require(
        isinstance(value, dict)
        and set(value) == {"path", "sha256"}
        and isinstance(value["path"], str)
        and isinstance(value["sha256"], str)
        and re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) is not None,
        "PLATFORM_GATE_FILE_INVALID",
    )
    path = Path(value["path"])
    require(
        path.is_absolute()
        and ".." not in path.parts
        and not any(p.is_symlink() for p in (path, *path.parents)),
        "PLATFORM_GATE_FILE_INVALID",
    )
    info = path.stat()
    require(
        path.is_file()
        and info.st_uid == os.getuid()
        and info.st_mode & 0o077 == 0
        and 0 < info.st_size <= 1024**2
        and hashlib.sha256(path.read_bytes()).hexdigest() == value["sha256"],
        "PLATFORM_GATE_FILE_CHANGED",
    )
    return path


def tls_context(value: Any) -> ssl.SSLContext:
    require(
        isinstance(value, dict) and set(value) == {"ca", "client", "peer_uri"},
        "PLATFORM_GATE_TLS_INVALID",
    )
    peer = value["peer_uri"]
    require(
        peer is None
        or (
            isinstance(peer, str)
            and len(peer) <= 2048
            and re.fullmatch(
                r"spiffe://[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*",
                peer,
            )
            is not None
            and not any(part in {".", ".."} for part in peer.split("/")[3:])
        ),
        "PLATFORM_GATE_TLS_INVALID",
    )
    context = ssl.create_default_context(cafile=str(pinned_file(value["ca"])))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(["http/1.1"])
    client = value["client"]
    if client is not None:
        require(
            isinstance(client, dict) and set(client) == {"certificate", "key"},
            "PLATFORM_GATE_TLS_INVALID",
        )
        context.load_cert_chain(
            str(pinned_file(client["certificate"])),
            str(pinned_file(client["key"])),
            password="",
        )
    return context


def validate(gate: Any, instance: dict[str, Any], mode: str) -> dict[str, Any]:
    require(isinstance(gate, dict), "PLATFORM_GATE_INVALID")
    common = {"kind", "timeout_seconds", "interval_seconds"}
    require(gate.get("kind") in {"docker-health", "http"}, "PLATFORM_GATE_INVALID")
    extra = {"endpoint", "path", "request_timeout_seconds", "tls", "body"}
    require(
        set(gate) == common | (extra if gate["kind"] == "http" else set()),
        "PLATFORM_GATE_INVALID",
    )
    require(
        type(gate["timeout_seconds"]) is int
        and 1 <= gate["timeout_seconds"] <= 600
        and type(gate["interval_seconds"]) is int
        and 1 <= gate["interval_seconds"] <= min(30, gate["timeout_seconds"]),
        "PLATFORM_GATE_TIMEOUT_INVALID",
    )
    if gate["kind"] == "docker-health":
        return dict(gate)
    require(
        type(gate["request_timeout_seconds"]) is int
        and 1 <= gate["request_timeout_seconds"] <= min(10, gate["timeout_seconds"]),
        "PLATFORM_GATE_TIMEOUT_INVALID",
    )
    endpoints = [r for r in instance["endpoints"] if r["name"] == gate["endpoint"]]
    require(len(endpoints) == 1, "PLATFORM_GATE_ENDPOINT_INVALID")
    endpoint = endpoints[0]
    origin = urlsplit(endpoint["url"])
    require(
        origin.scheme == endpoint["protocol"]
        and origin.scheme in {"https", "http"}
        and origin.hostname is not None
        and origin.port is not None
        and origin.username is None
        and origin.password is None
        and origin.path in {"", "/"}
        and not origin.query
        and not origin.fragment
        and gate["path"] in PATHS,
        "PLATFORM_GATE_ENDPOINT_INVALID",
    )
    if origin.scheme == "http":
        require(
            mode == "local"
            and origin.hostname in {"127.0.0.1", "::1", "localhost"}
            and gate["tls"] is None,
            "PLATFORM_GATE_PLAINTEXT_REFUSED",
        )
    else:
        tls_context(gate["tls"])
    body = gate["body"]
    require(
        isinstance(body, dict)
        and set(body) == {"kind", "expected"}
        and body["kind"] in {"json", "json-fields", "text"},
        "PLATFORM_GATE_BODY_INVALID",
    )
    expected = body["expected"]
    if body["kind"] == "text":
        require(isinstance(expected, str), "PLATFORM_GATE_BODY_INVALID")
    else:
        require(
            isinstance(expected, dict)
            and 0 < len(expected) <= 32
            and all(
                isinstance(k, str)
                and len(k) <= 128
                and type(v) in {str, int, bool, type(None)}
                for k, v in expected.items()
            ),
            "PLATFORM_GATE_BODY_INVALID",
        )
    require(
        len(json.dumps(expected, allow_nan=False).encode()) <= 4096,
        "PLATFORM_GATE_BODY_INVALID",
    )
    if gate["path"] in {"/healthz", "/readyz"}:
        require(
            body
            == {
                "kind": "json",
                "expected": {"status": "ready" if gate["path"] == "/readyz" else "ok"},
            },
            "PLATFORM_GATE_CANONICAL_BODY_REQUIRED",
        )
    return {**gate, "origin": endpoint["url"]}


def unique_pairs(rows: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in rows:
        require(key not in result, "PLATFORM_GATE_RESPONSE_INVALID")
        result[key] = value
    return result


def invalid_constant(value: str) -> NoReturn:
    raise ReadinessError("PLATFORM_GATE_RESPONSE_INVALID")


def match_body(specification: dict[str, Any], content_type: str, body: bytes) -> bool:
    require(len(body) <= LIMIT, "PLATFORM_GATE_RESPONSE_TOO_LARGE")
    text = body.decode("utf-8")
    expected = specification["expected"]
    if specification["kind"] == "text":
        return bool(text == expected)
    require(
        content_type.split(";", 1)[0].strip().lower() == "application/json",
        "PLATFORM_GATE_CONTENT_TYPE_INVALID",
    )
    actual = json.loads(
        text,
        object_pairs_hook=unique_pairs,
        parse_constant=invalid_constant,
    )
    if specification["kind"] == "json":
        return bool(
            json.dumps(actual, sort_keys=True, allow_nan=False)
            == json.dumps(expected, sort_keys=True, allow_nan=False)
        )
    return isinstance(actual, dict) and all(
        key in actual and type(actual[key]) is type(value) and actual[key] == value
        for key, value in expected.items()
    )


def probe(request: dict[str, Any]) -> dict[str, Any]:
    origin = urlsplit(request["origin"])
    connection: http.client.HTTPConnection
    if origin.scheme == "https":
        connection = http.client.HTTPSConnection(
            origin.hostname,
            origin.port,
            timeout=request["request_timeout_seconds"],
            context=tls_context(request["tls"]),
        )
    else:
        require(
            origin.scheme == "http"
            and origin.hostname in {"127.0.0.1", "::1", "localhost"}
            and request["tls"] is None,
            "PLATFORM_GATE_PLAINTEXT_REFUSED",
        )
        connection = http.client.HTTPConnection(
            origin.hostname, origin.port, timeout=request["request_timeout_seconds"]
        )
    require(request["path"] in PATHS, "PLATFORM_GATE_ENDPOINT_INVALID")
    try:
        connection.connect()
        if origin.scheme == "https" and request["tls"]["peer_uri"] is not None:
            peer = cast(ssl.SSLSocket, connection.sock).getpeercert()
            require(
                peer is not None
                and [
                    value
                    for kind, value in cast(
                        tuple[tuple[str, str], ...], peer.get("subjectAltName", ())
                    )
                    if kind == "URI"
                ]
                == [request["tls"]["peer_uri"]],
                "PLATFORM_GATE_PEER_IDENTITY_MISMATCH",
            )
        connection.request(
            "GET",
            request["path"],
            headers={
                "Accept": "application/json, text/plain",
                "Cache-Control": "no-cache",
            },
        )
        response = connection.getresponse()
        if response.status != 200:
            return {
                "status": (
                    "NOT_READY"
                    if response.status in {429, 502, 503, 504}
                    else "BLOCKED"
                ),
                "code": "PLATFORM_GATE_HTTP_NOT_READY",
                "response_status": response.status,
            }
        require(
            response.getheader("Content-Encoding", "identity") == "identity",
            "PLATFORM_GATE_RESPONSE_ENCODING_INVALID",
        )
        content_length = response.getheader("Content-Length")
        require(
            content_length is None
            or (content_length.isdigit() and int(content_length) <= LIMIT),
            "PLATFORM_GATE_RESPONSE_TOO_LARGE",
        )
        verified = match_body(
            request["body"],
            response.getheader("Content-Type", ""),
            response.read(LIMIT + 1),
        )
        return {
            "status": "READY" if verified else "BLOCKED",
            "code": (
                "PLATFORM_GATE_VERIFIED" if verified else "PLATFORM_GATE_BODY_MISMATCH"
            ),
            "response_status": response.status,
        }
    finally:
        connection.close()


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536, "PLATFORM_GATE_REQUEST_TOO_LARGE")
        result = probe(json.loads(raw, object_pairs_hook=unique_pairs))
    except ssl.SSLCertVerificationError:
        result = {"status": "BLOCKED", "code": "PLATFORM_GATE_TLS_VERIFICATION_FAILED"}
    except ssl.SSLError:
        result = {"status": "BLOCKED", "code": "PLATFORM_GATE_TLS_FAILED"}
    except ReadinessError as error:
        result = {"status": "BLOCKED", "code": str(error)}
    except (OSError, http.client.HTTPException):
        result = {"status": "NOT_READY", "code": "PLATFORM_GATE_TRANSPORT_NOT_READY"}
    except (ValueError, KeyError, TypeError, RecursionError):
        result = {"status": "BLOCKED", "code": "PLATFORM_GATE_RESPONSE_INVALID"}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
