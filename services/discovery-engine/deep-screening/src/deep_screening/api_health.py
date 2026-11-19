"""Cheap network-profile self probe: only stdlib and this API's public CA."""

import ssl
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        raise ValueError("DSS_API_HEALTH_REDIRECT_REFUSED")


def main() -> None:
    context = ssl.create_default_context(
        cafile="/run/secrets/operator-trust/api-ca.crt"
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
        urllib.request.HTTPSHandler(context=context),
    )
    with opener.open("https://127.0.0.1:8080/readyz", timeout=2) as response:
        if response.status != 200 or response.read(33) != b'{"status":"ready"}':
            raise ValueError("DSS_API_NOT_READY")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError):
        raise SystemExit(1) from None
