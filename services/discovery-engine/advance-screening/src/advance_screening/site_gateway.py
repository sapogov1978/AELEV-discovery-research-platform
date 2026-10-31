"""Read public material only through this owner's HTTPS/mTLS gateway identity."""

from __future__ import annotations

import http.client
import json
import re
import ssl
from typing import cast
from urllib.parse import urlsplit

from .environment import require_setting
from .events import encode
from .site_material import MAX_BYTES, CollectionError, Response


class GatewayError(CollectionError):
    """Carry only a bounded transport code into the durable failure journal."""

    def __init__(self, code: str) -> None:
        super().__init__(
            code
            if re.fullmatch(r"(?:EGRESS_|ASC_GATEWAY_|ASC_SITE_)[A-Z_]{1,64}", code)
            else "ASC_GATEWAY_REJECTED"
        )


def rejection_code(body: bytes) -> str:
    """Preserve a bounded provider code, never its message or raw payload."""
    try:
        loaded = json.loads(body) if len(body) <= 4096 else None
        code = (
            cast(dict[str, object], loaded).get("code")
            if isinstance(loaded, dict)
            else None
        )
        if isinstance(code, str) and re.fullmatch(r"EGRESS_[A-Z_]{1,64}", code):
            return code
    except (ValueError, UnicodeError):
        pass
    return "ASC_GATEWAY_REJECTED"


class Gateway:
    def __init__(self) -> None:
        endpoint = urlsplit(require_setting("AELEV_ASC_EGRESS_GATEWAY_URL"))
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username
            or endpoint.password
            or endpoint.path.rstrip("/")
            or endpoint.query
            or endpoint.fragment
        ):
            raise GatewayError("ASC_GATEWAY_HTTPS_REQUIRED")
        self.host, self.port = endpoint.hostname, endpoint.port or 443
        self.context = ssl.create_default_context(
            cafile=require_setting("AELEV_ASC_EGRESS_CA_FILE")
        )
        self.context.load_cert_chain(
            require_setting("AELEV_ASC_EGRESS_CERT_FILE"),
            require_setting("AELEV_ASC_EGRESS_KEY_FILE"),
        )

    def __call__(self, url: str) -> Response:
        connection = http.client.HTTPSConnection(
            self.host, self.port, context=self.context, timeout=25
        )
        try:
            connection.request(
                "POST",
                "/v1/fetch",
                encode(
                    {
                        "method": "GET",
                        "url": url,
                        "headers": {
                            "accept": "text/html,application/xhtml+xml",
                            "user-agent": "AELEV-Advance-Screening/1",
                        },
                        "body": "",
                        "max_bytes": MAX_BYTES,
                        "truncate": True,
                    }
                ),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            body = response.read(MAX_BYTES + 1)
            headers = {key.lower(): value for key, value in response.getheaders()}
            if headers.get("x-aelev-egress-result") != "ALLOWED":
                raise GatewayError(rejection_code(body))
            if len(body) > MAX_BYTES:
                raise GatewayError("ASC_SITE_RESPONSE_TOO_LARGE")
            return Response(response.status, headers, body)
        except ssl.SSLCertVerificationError as error:
            code = (
                "ASC_GATEWAY_TLS_CERTIFICATE_EXPIRED"
                if error.verify_code == 10
                else "ASC_GATEWAY_TLS_VERIFY_FAILED"
            )
            raise GatewayError(code) from None
        finally:
            connection.close()
