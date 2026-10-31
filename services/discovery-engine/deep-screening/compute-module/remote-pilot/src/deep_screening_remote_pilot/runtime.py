"""Process entry point for the exact Deep Screening remote pilot gateway."""

from __future__ import annotations

import json
import logging
import signal

from .configuration import Settings
from .gateway import GatewayServer, GatewayState, server_context
from .provider import ConfiguredProvider, ProviderError

LOGGER = logging.getLogger("deep_screening.remote_pilot")


def run() -> None:
    """Validate configuration, publish blocked readiness, and serve owner calls."""
    settings = Settings.environment()
    provider = ConfiguredProvider(
        settings.endpoints,
        settings.api_key_file,
        inference_timeout_seconds=settings.provider_timeout_seconds,
        probe_timeout_seconds=settings.probe_timeout_seconds,
    )
    gateway = GatewayState(settings, provider)
    gateway.force_probe()
    server = GatewayServer((settings.bind_address, settings.port), gateway)
    if not settings.insecure_local:
        server.socket = server_context(settings).wrap_socket(
            server.socket, server_side=True
        )

    def stop(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOGGER.info(
        json.dumps(
            {
                "event": "deep_screening_remote_pilot_started",
                "bind_address": settings.bind_address,
                "port": settings.port,
                "tls": not settings.insecure_local,
            },
            sort_keys=True,
        )
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run()
    except (OSError, ProviderError, ValueError) as error:
        LOGGER.error(
            json.dumps(
                {
                    "event": "deep_screening_remote_pilot_failed",
                    "code": str(error),
                },
                sort_keys=True,
            )
        )
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
