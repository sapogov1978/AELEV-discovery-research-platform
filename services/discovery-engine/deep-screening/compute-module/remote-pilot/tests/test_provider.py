from __future__ import annotations

import json
from pathlib import Path
from urllib.request import Request

import pytest

from deep_screening_remote_pilot.configuration import ProviderEndpoints
from deep_screening_remote_pilot.provider import (
    ProviderClient,
    ProviderError,
    ResponseLike,
    read_api_key,
)


class Response:
    def __init__(self, value: object, status: int = 200) -> None:
        self.status = status
        self.payload = json.dumps(value).encode()
        self.closed = False

    def read(self, amount: int = -1) -> bytes:
        return self.payload[:amount]

    def close(self) -> None:
        self.closed = True


def endpoints() -> ProviderEndpoints:
    return ProviderEndpoints(
        responses="https://workspace.example/compatible-mode/v1/responses",
        models="https://workspace.example/api/v1/models",
    )


def test_probe_uses_exact_model_and_bearer_secret() -> None:
    calls: list[tuple[Request, float]] = []

    def transport(request: Request, timeout: float) -> ResponseLike:
        calls.append((request, timeout))
        return Response({"output": {"models": [{"model": "qwen3.8-max-0902"}]}})

    ProviderClient(
        endpoints(),
        "secret-value",
        inference_timeout_seconds=120,
        probe_timeout_seconds=5,
        transport=transport,
    ).probe()
    request, timeout = calls[0]
    assert request.full_url.startswith("https://workspace.example/api/v1/models?")
    assert "model=qwen3.8-max-0902" in request.full_url
    assert request.get_header("Authorization") == "Bearer secret-value"
    assert timeout == 5


def test_inference_performs_one_call_and_extracts_structured_text() -> None:
    calls = 0

    def transport(request: Request, timeout: float) -> ResponseLike:
        del request, timeout
        nonlocal calls
        calls += 1
        response_value: dict[str, object] = {
            "status": "completed",
            "model": "qwen3.8-max-0902",
            "output": [
                {"type": "reasoning", "summary": []},
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {
                                    "decision": "REVIEW",
                                    "candidates": [],
                                    "unknown_scope": "Insufficient evidence.",
                                }
                            ),
                        }
                    ],
                },
            ],
        }
        return Response(response_value)

    value = ProviderClient(
        endpoints(),
        "secret",
        inference_timeout_seconds=120,
        probe_timeout_seconds=5,
        transport=transport,
    ).infer(b"{}")
    assert value["decision"] == "REVIEW"
    assert calls == 1


def test_timeout_after_possible_dispatch_is_ambiguous_and_not_retried() -> None:
    calls = 0

    def transport(request: Request, timeout: float) -> ResponseLike:
        del request, timeout
        nonlocal calls
        calls += 1
        raise TimeoutError()

    client = ProviderClient(
        endpoints(),
        "secret",
        inference_timeout_seconds=120,
        probe_timeout_seconds=5,
        transport=transport,
    )
    with pytest.raises(ProviderError, match="RESULT_UNKNOWN") as captured:
        client.infer(b"{}")
    assert captured.value.ambiguous is True
    assert calls == 1


def test_api_key_must_be_a_bounded_regular_file(tmp_path: Path) -> None:
    key = tmp_path / "api-key"
    key.write_text("secret-value\n")
    assert read_api_key(key) == "secret-value"
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(ProviderError, match="FILE_INVALID"):
        read_api_key(link)
