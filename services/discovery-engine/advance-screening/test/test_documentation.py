"""Check the service's own API inventory without storage, identity or network."""

import re
from pathlib import Path
from typing import cast

from fastapi import FastAPI
from fastapi.routing import APIRoute
from test_preview import client

ROOT = Path(__file__).resolve().parents[1]


def test_endpoint_inventory_covers_actual_routes() -> None:
    browser, _ = client(frozenset())
    documented = (ROOT / "ENDPOINTS.md").read_text()
    operations = [
        (method, route.path)
        for route in cast(FastAPI, browser.app).routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
        if method in {"GET", "POST"}
    ]
    assert operations
    for method, path in operations:
        assert f"{method} {path}" in documented, (method, path)


def test_operator_openapi_does_not_require_an_idempotency_header() -> None:
    browser, _ = client(frozenset())
    schema = cast(FastAPI, browser.app).openapi()
    for path in (
        "/jobs/{job_id}/decision",
        "/model/training",
        "/processes/{role}/commands",
    ):
        parameters = schema["paths"][path]["post"].get("parameters", [])
        assert not any(
            item["in"] == "header" and item["name"].lower() == "idempotency-key"
            for item in parameters
        )


def test_model_formats_and_current_training_gate_are_documented() -> None:
    specification = (ROOT / "SPEC.md").read_text()
    provider = (ROOT / "src/advance_screening/qwen.py").read_text()
    versions = set(re.findall(r'"(QWEN3_SITE_V[0-9]+)"', provider))
    assert versions
    for version in versions:
        assert version in specification
    for name in ("README.md", "SPEC.md", "TASKS.md"):
        assert "TODO_MVP_ASC_LORA_REAL_VALIDATION" in (ROOT / name).read_text()
    endpoints = (ROOT / "ENDPOINTS.md").read_text()
    assert "discovery-cascade.md#операторский-поиск" in endpoints
    assert "`*`" in endpoints and "`?`" in endpoints
