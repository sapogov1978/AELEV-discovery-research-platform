"""Closed configuration for the Deep Screening remote pilot gateway."""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
WORKSPACE_HOST = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
    r"(?:cn-beijing|ap-southeast-1|ap-northeast-1|eu-central-1|"
    r"us-east-1|cn-hongkong)\.maas\.aliyuncs\.com$"
)
TRIAL_HOST = re.compile(
    r"^trial\.(?:cn-beijing|ap-southeast-1|cn-hongkong)\.maas\.aliyuncs\.com$"
)
LEGACY_HOSTS = frozenset(
    {
        "dashscope.aliyuncs.com",
        "dashscope-intl.aliyuncs.com",
        "dashscope-us.aliyuncs.com",
        "cn-hongkong.dashscope.aliyuncs.com",
    }
)
MODEL_ID = "qwen3.8-max-0902"
REASONING_EFFORT = "xhigh"
PROVIDER = "ALIBABA_MODEL_STUDIO"


@dataclass(frozen=True)
class ProviderEndpoints:
    """Exact official endpoints derived from one regional base URL."""

    responses: str
    models: str


@dataclass(frozen=True)
class Settings:
    """Validated immutable process settings."""

    release_digest: str
    bind_address: str
    port: int
    tls_root: Path
    insecure_local: bool
    allowed_client_spiffe_id: str | None
    api_key_file: Path
    endpoints: ProviderEndpoints
    provider_timeout_seconds: float
    probe_timeout_seconds: float
    probe_interval_seconds: float
    max_output_tokens: int

    @classmethod
    def environment(cls) -> Settings:
        """Load the closed remote-pilot profile from the environment."""
        if os.environ.get("AELEV_DSS_COMPUTE_MODE") != "REMOTE_PILOT":
            raise ValueError("DSS_REMOTE_PILOT_MODE_INVALID")
        if os.environ.get("AELEV_DSS_REMOTE_PROVIDER") != PROVIDER:
            raise ValueError("DSS_REMOTE_PROVIDER_INVALID")
        if os.environ.get("AELEV_DSS_REMOTE_PROVIDER_MODEL_ID") != MODEL_ID:
            raise ValueError("DSS_REMOTE_MODEL_INVALID")
        if (
            os.environ.get("AELEV_DSS_REMOTE_PROVIDER_REASONING_EFFORT")
            != REASONING_EFFORT
        ):
            raise ValueError("DSS_REMOTE_REASONING_INVALID")
        if os.environ.get("AELEV_DSS_REMOTE_PROVIDER_MAX_CONCURRENCY") != "1":
            raise ValueError("DSS_REMOTE_CONCURRENCY_INVALID")
        release_digest = os.environ.get(
            "AELEV_DSS_MODEL_MODULE_RELEASE_DIGEST", ""
        ).strip()
        if not DIGEST.fullmatch(release_digest):
            raise ValueError("DSS_REMOTE_RELEASE_DIGEST_INVALID")
        bind_address = os.environ.get(
            "AELEV_DSS_MODEL_MODULE_BIND_ADDRESS", "0.0.0.0"
        ).strip()
        if not bind_address:
            raise ValueError("DSS_REMOTE_BIND_ADDRESS_INVALID")
        port = _integer("AELEV_DSS_MODEL_MODULE_PORT", 18486, minimum=1, maximum=65535)
        insecure_local = _boolean("AELEV_DSS_MODEL_MODULE_INSECURE_LOCAL", False)
        if insecure_local and not _loopback(bind_address):
            raise ValueError("DSS_REMOTE_INSECURE_NON_LOOPBACK_FORBIDDEN")
        tls_root_raw = os.environ.get("AELEV_DSS_MODEL_MODULE_TLS_ROOT", "").strip()
        api_key_file_raw = os.environ.get(
            "AELEV_DSS_REMOTE_PROVIDER_API_KEY_FILE", ""
        ).strip()
        if not tls_root_raw or not Path(tls_root_raw).is_absolute():
            raise ValueError("DSS_REMOTE_TLS_ROOT_INVALID")
        if not api_key_file_raw or not Path(api_key_file_raw).is_absolute():
            raise ValueError("DSS_REMOTE_API_KEY_FILE_INVALID")
        allowed_client_spiffe_id = os.environ.get(
            "AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID", ""
        ).strip()
        if insecure_local:
            if allowed_client_spiffe_id:
                raise ValueError("DSS_REMOTE_INSECURE_IDENTITY_INVALID")
            allowed_client_spiffe_id = None
        elif not _spiffe_id(allowed_client_spiffe_id):
            raise ValueError("DSS_REMOTE_CLIENT_SPIFFE_ID_INVALID")
        return cls(
            release_digest=release_digest,
            bind_address=bind_address,
            port=port,
            tls_root=Path(tls_root_raw).resolve(),
            insecure_local=insecure_local,
            allowed_client_spiffe_id=allowed_client_spiffe_id,
            api_key_file=Path(api_key_file_raw).resolve(),
            endpoints=provider_endpoints(
                os.environ.get("AELEV_DSS_REMOTE_PROVIDER_BASE_URL", "")
            ),
            provider_timeout_seconds=_number(
                "AELEV_DSS_REMOTE_PROVIDER_TIMEOUT_SECONDS", 120.0, 1.0, 240.0
            ),
            probe_timeout_seconds=_number(
                "AELEV_DSS_REMOTE_PROVIDER_PROBE_TIMEOUT_SECONDS", 5.0, 1.0, 15.0
            ),
            probe_interval_seconds=_number(
                "AELEV_DSS_REMOTE_PROVIDER_PROBE_INTERVAL_SECONDS", 60.0, 15.0, 600.0
            ),
            max_output_tokens=_integer(
                "AELEV_DSS_REMOTE_PROVIDER_MAX_OUTPUT_TOKENS",
                32768,
                minimum=1024,
                maximum=65536,
            ),
        )


def provider_endpoints(base_url: str) -> ProviderEndpoints:
    """Accept only documented Alibaba Model Studio regional endpoints."""
    parsed = urlsplit(base_url.strip())
    hostname = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("DSS_REMOTE_PROVIDER_BASE_URL_INVALID") from error
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username
        or parsed.password
        or port not in {None, 443}
        or parsed.path.rstrip("/") != "/compatible-mode/v1"
        or parsed.query
        or parsed.fragment
        or not (
            WORKSPACE_HOST.fullmatch(hostname)
            or TRIAL_HOST.fullmatch(hostname)
            or hostname in LEGACY_HOSTS
        )
    ):
        raise ValueError("DSS_REMOTE_PROVIDER_BASE_URL_INVALID")
    authority = hostname if port is None else f"{hostname}:{port}"
    return ProviderEndpoints(
        responses=urlunsplit(
            ("https", authority, "/compatible-mode/v1/responses", "", "")
        ),
        models=urlunsplit(("https", authority, "/api/v1/models", "", "")),
    )


def _boolean(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "true" if default else "false").strip().lower()
    if raw not in {"true", "false"}:
        raise ValueError(f"{name}_INVALID")
    return raw == "true"


def _integer(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name}_INVALID") from error
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{name}_INVALID")
    return value


def _number(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name}_INVALID") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"{name}_INVALID")
    return value


def _loopback(address: str) -> bool:
    if address == "localhost":
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _spiffe_id(value: str) -> bool:
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        return False
    return bool(
        parsed.scheme == "spiffe"
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and port is None
        and parsed.path.startswith("/")
        and parsed.path != "/"
        and not parsed.query
        and not parsed.fragment
    )
