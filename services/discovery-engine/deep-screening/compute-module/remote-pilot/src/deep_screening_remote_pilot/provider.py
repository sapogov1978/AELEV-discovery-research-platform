"""Single-attempt client for the official Alibaba Model Studio APIs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .configuration import MODEL_ID, ProviderEndpoints

MAX_PROVIDER_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_MODELS_RESPONSE_BYTES = 512 * 1024


class ProviderError(RuntimeError):
    """A provider request failed without exposing its response body."""

    def __init__(self, code: str, *, ambiguous: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.ambiguous = ambiguous


class ResponseLike(Protocol):
    """Minimal urllib response interface used by the adapter."""

    status: int

    def read(self, amount: int = -1) -> bytes: ...

    def close(self) -> None: ...


class Transport(Protocol):
    """Injectable one-shot HTTP transport."""

    def __call__(self, request: Request, timeout: float) -> ResponseLike: ...


class NoRedirect(HTTPRedirectHandler):
    """Reject provider endpoint changes."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


class ProviderClient:
    """Exact provider adapter with no retries, proxy inheritance, or redirects."""

    def __init__(
        self,
        endpoints: ProviderEndpoints,
        api_key: str,
        *,
        inference_timeout_seconds: float,
        probe_timeout_seconds: float,
        transport: Transport | None = None,
    ) -> None:
        self.endpoints = endpoints
        self._api_key = api_key
        self.inference_timeout_seconds = inference_timeout_seconds
        self.probe_timeout_seconds = probe_timeout_seconds
        opener = build_opener(ProxyHandler({}), NoRedirect())
        self._transport: Transport = transport or (
            lambda request, timeout: cast(
                ResponseLike, opener.open(request, timeout=timeout)
            )
        )

    def probe(self) -> None:
        """Verify credential scope and exact snapshot availability without inference."""
        query = urlencode(
            {"model": MODEL_ID, "page_no": 1, "page_size": 20, "language": "en-US"}
        )
        value = self._json_request(
            Request(
                self.endpoints.models + "?" + query,
                method="GET",
                headers=self._headers(),
            ),
            self.probe_timeout_seconds,
            MAX_MODELS_RESPONSE_BYTES,
            ambiguous=False,
        )
        output_value = value.get("output")
        if not isinstance(output_value, dict):
            raise ProviderError("DSS_REMOTE_MODEL_ACCESS_NOT_CONFIRMED")
        output = cast(dict[str, object], output_value)
        models_value = output.get("models")
        if not isinstance(models_value, list):
            raise ProviderError("DSS_REMOTE_MODEL_ACCESS_NOT_CONFIRMED")
        models = cast(list[object], models_value)
        found = False
        for item_value in models:
            if not isinstance(item_value, dict):
                continue
            item = cast(dict[str, object], item_value)
            if item.get("model") == MODEL_ID:
                found = True
                break
        if not found:
            raise ProviderError("DSS_REMOTE_MODEL_ACCESS_NOT_CONFIRMED")

    def infer(self, payload: bytes) -> dict[str, object]:
        """Perform exactly one synchronous Responses API call."""
        value = self._json_request(
            Request(
                self.endpoints.responses,
                data=payload,
                method="POST",
                headers=self._headers(),
            ),
            self.inference_timeout_seconds,
            MAX_PROVIDER_RESPONSE_BYTES,
            ambiguous=True,
        )
        if value.get("status") != "completed" or value.get("model") != MODEL_ID:
            raise ProviderError("DSS_REMOTE_PROVIDER_RESULT_INCOMPLETE")
        output_value = value.get("output")
        if not isinstance(output_value, list):
            raise ProviderError("DSS_REMOTE_PROVIDER_RESPONSE_INVALID")
        output = cast(list[object], output_value)
        texts: list[str] = []
        for item_value in output:
            if not isinstance(item_value, dict):
                continue
            item = cast(dict[str, object], item_value)
            if item.get("type") != "message":
                continue
            content_value = item.get("content")
            if not isinstance(content_value, list):
                continue
            for part_value in cast(list[object], content_value):
                if (
                    isinstance(part_value, dict)
                    and (part := cast(dict[str, object], part_value)).get("type")
                    == "output_text"
                    and isinstance(part.get("text"), str)
                ):
                    texts.append(cast(str, part["text"]))
        if len(texts) != 1:
            raise ProviderError("DSS_REMOTE_PROVIDER_RESPONSE_INVALID")
        try:
            decoded: object = json.loads(texts[0])
        except json.JSONDecodeError as error:
            raise ProviderError("DSS_REMOTE_PROVIDER_OUTPUT_INVALID") from error
        if not isinstance(decoded, dict):
            raise ProviderError("DSS_REMOTE_PROVIDER_OUTPUT_INVALID")
        return cast(dict[str, object], decoded)

    def _json_request(
        self,
        request: Request,
        timeout: float,
        maximum: int,
        *,
        ambiguous: bool,
    ) -> dict[str, object]:
        try:
            response = self._transport(request, timeout)
        except HTTPError as error:
            error.close()
            raise ProviderError(_http_code(error.code), ambiguous=False) from error
        except (TimeoutError, URLError, OSError) as error:
            raise ProviderError(
                "DSS_REMOTE_PROVIDER_RESULT_UNKNOWN"
                if ambiguous
                else "DSS_REMOTE_PROVIDER_UNREACHABLE",
                ambiguous=ambiguous,
            ) from error
        try:
            payload = response.read(maximum + 1)
            status = response.status
        finally:
            response.close()
        if status != 200:
            raise ProviderError(_http_code(status), ambiguous=False)
        if len(payload) > maximum:
            raise ProviderError("DSS_REMOTE_PROVIDER_RESPONSE_TOO_LARGE")
        try:
            decoded: object = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ProviderError("DSS_REMOTE_PROVIDER_RESPONSE_INVALID") from error
        if not isinstance(decoded, dict):
            raise ProviderError("DSS_REMOTE_PROVIDER_RESPONSE_INVALID")
        return cast(dict[str, object], decoded)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": "Bearer " + self._api_key,
            "Content-Type": "application/json",
            "User-Agent": "AELEV-Deep-Screening-Remote-Pilot/1.0",
        }


class ConfiguredProvider:
    """Reload the file credential for every probe or inference call."""

    def __init__(
        self,
        endpoints: ProviderEndpoints,
        api_key_file: Path,
        *,
        inference_timeout_seconds: float,
        probe_timeout_seconds: float,
    ) -> None:
        self.endpoints = endpoints
        self.api_key_file = api_key_file
        self.inference_timeout_seconds = inference_timeout_seconds
        self.probe_timeout_seconds = probe_timeout_seconds

    def probe(self) -> None:
        self._client().probe()

    def infer(self, payload: bytes) -> dict[str, object]:
        return self._client().infer(payload)

    def _client(self) -> ProviderClient:
        return ProviderClient(
            self.endpoints,
            read_api_key(self.api_key_file),
            inference_timeout_seconds=self.inference_timeout_seconds,
            probe_timeout_seconds=self.probe_timeout_seconds,
        )


def read_api_key(path: Path) -> str:
    """Read a bounded regular secret file without accepting symlink substitution."""
    try:
        metadata = path.lstat()
    except OSError as error:
        raise ProviderError("DSS_REMOTE_API_KEY_UNREADABLE") from error
    if path.is_symlink() or not path.is_file() or metadata.st_size > 8_192:
        raise ProviderError("DSS_REMOTE_API_KEY_FILE_INVALID")
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        raise ProviderError("DSS_REMOTE_API_KEY_UNREADABLE") from error
    if not value or any(character.isspace() for character in value):
        raise ProviderError("DSS_REMOTE_API_KEY_INVALID")
    return value


def _http_code(status: int) -> str:
    if status in {401, 403}:
        return "DSS_REMOTE_PROVIDER_AUTHORIZATION_FAILED"
    if status == 429:
        return "DSS_REMOTE_PROVIDER_QUOTA_OR_RATE_LIMIT"
    if 400 <= status < 500:
        return "DSS_REMOTE_PROVIDER_REQUEST_REJECTED"
    if 500 <= status < 600:
        return "DSS_REMOTE_PROVIDER_UNAVAILABLE"
    return "DSS_REMOTE_PROVIDER_RESPONSE_INVALID"
