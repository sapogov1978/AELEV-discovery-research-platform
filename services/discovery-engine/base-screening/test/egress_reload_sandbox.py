"""Two bounded reads around an operator-controlled identity renewal outside runtime."""

from __future__ import annotations

import json
import sys
from unittest.mock import patch

import httpx

from base_screening.egress import GatewayConnection
from base_screening.triage import GatewayFetcher


def main() -> None:
    connection = GatewayConnection.from_env(timeout_seconds=7)
    original = GatewayConnection.client
    clients = 0

    def tracked(
        self: GatewayConnection, *, transport: httpx.BaseTransport | None = None
    ) -> httpx.Client:
        nonlocal clients
        clients += 1
        return original(self, transport=transport)

    fetcher = GatewayFetcher(
        connection,
        timeout_seconds=7,
        max_bytes=4096,
        robots_max_bytes=131072,
        user_agent="AELEV-Base-Screening-Renewal-Check/1.0",
    )
    try:
        with patch.object(GatewayConnection, "client", tracked):
            first = fetcher.fetch("https://www.usa.gov/")
            before = connection.identity_revision()
            assert clients == 1
            sys.stdout.write(
                json.dumps(
                    {
                        "phase": "BEFORE_RENEWAL",
                        "clients": clients,
                        "bytes": len(first.content),
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
            assert sys.stdin.readline().strip() == "CONTINUE"
            assert connection.identity_revision() != before
            second = fetcher.fetch("https://www.usa.gov/")
            assert clients == 2
            sys.stdout.write(
                json.dumps(
                    {
                        "phase": "AFTER_RENEWAL",
                        "clients": clients,
                        "bytes": len(second.content),
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
    finally:
        fetcher.close()


if __name__ == "__main__":
    main()
