"""Bounded technical causes, never exception messages or model verdicts."""

from __future__ import annotations

from typing import Any

from .model_runtime import ModelUnavailable

HOST_REASONS = frozenset(
    {
        "HOST_MEMORY_BUDGET_UNAVAILABLE",
        "GPU_MEMORY_BUDGET_UNAVAILABLE",
        "GPU_PROCESS_BUDGET_EXCEEDED",
        "GPU_DEVICE_BUDGET_EXCEEDED",
        "HOST_MEMORY_PRESSURE_OR_PROCESS_BUDGET",
        "FULL_GPU_OFFLOAD_NOT_CONFIRMED",
        "MODEL_STARTUP_TIMEOUT",
        "MODEL_PROCESS_EXITED",
        "MODEL_PORT_UNAVAILABLE",
        "MODEL_PROCESS_START_FAILED",
    }
)
TRANSIENT_CODES = frozenset(
    {
        "ASC_QWEN_TIMEOUT",
        "ASC_QWEN_CONNECTION_REFUSED",
        "ASC_QWEN_CONNECTION_INTERRUPTED",
        "ASC_QWEN_TRANSPORT_ERROR",
        "ASC_QWEN_RUNTIME_BUSY",
        "ASC_QWEN_RUNTIME_NOT_READY",
        "ASC_QWEN_UPSTREAM_UNAVAILABLE",
        "ASC_QWEN_HOST_STARTING",
        *(
            "ASC_QWEN_" + reason
            for reason in HOST_REASONS
            if "OFFLOAD" not in reason
            and "PORT" not in reason
            and "START_FAILED" not in reason
        ),
    }
)
SAFE_CODES = TRANSIENT_CODES | {
    "ASC_QWEN_SPIRE_IDENTITY_NOT_READY",
    *("ASC_QWEN_" + reason for reason in HOST_REASONS),
    "ASC_QWEN_FULL_GPU_OFFLOAD_NOT_CONFIRMED",
    "ASC_QWEN_HOST_NOT_READY",
    "ASC_QWEN_HOST_STOPPED",
    "ASC_QWEN_HOST_STATUS_INVALID",
    "ASC_QWEN_HOST_STATUS_UNAVAILABLE",
    "ASC_QWEN_HOST_IDENTITY_OR_HEARTBEAT_INVALID",
    "ASC_QWEN_MODEL_NOT_READY",
    "ASC_QWEN_AUTH_REJECTED",
    "ASC_QWEN_RESPONSE_TOO_LARGE",
    "ASC_QWEN_RESPONSE_INVALID",
    "ASC_QWEN_HTTP_ERROR",
    "ASC_QWEN_RUNTIME_UNAVAILABLE",
    "ASC_QWEN_RETRY_CANCELLED",
    "ASC_QWEN_CONTEXT_EXCEEDED",
    "ASC_QWEN_TEMPLATE_INVALID",
    "ASC_QWEN_BINARY_ANSWER_INVALID",
    "ASC_QWEN_REQUEST_TOO_LARGE",
    "ASC_QWEN_CONNECTION_IDENTITY_INVALID",
    "ASC_QWEN_CONNECTION_CONFIGURATION_UNAVAILABLE",
    "ASC_QWEN_CONNECTION_CONFIGURATION_INVALID",
    "ASC_QWEN_TRANSPORT_INVALID",
    "ASC_QWEN_REMOTE_DESCRIPTOR_INVALID",
    "ASC_QWEN_REMOTE_CREDENTIALS_INVALID",
    "ASC_QWEN_REMOTE_TLS_REJECTED",
    "ASC_QWEN_RELEASE_DIGEST_MISMATCH",
    "ASC_QWEN_RELEASE_INVALID",
    "ASC_MODEL_NOT_CONFIGURED",
}


def safe_code(error: Exception) -> str:
    code = str(error)
    return code if code in SAFE_CODES else "ASC_QWEN_RUNTIME_UNAVAILABLE"


class QwenFailure(ModelUnavailable):
    def __init__(self, code: str, attempts: list[dict[str, Any]] | None = None) -> None:
        super().__init__(code if code in SAFE_CODES else "ASC_QWEN_RUNTIME_UNAVAILABLE")
        self.attempts = list(attempts or [])
