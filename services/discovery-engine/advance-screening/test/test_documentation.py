"""Check the service's own API inventory without storage, identity or network."""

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
        "/processes/{role}/commands",
    ):
        parameters = schema["paths"][path]["post"].get("parameters", [])
        assert not any(
            item["in"] == "header" and item["name"].lower() == "idempotency-key"
            for item in parameters
        )


def test_opaque_provider_boundary_is_documented() -> None:
    specification = (ROOT / "SPEC.md").read_text()
    provider = (ROOT / "src/advance_screening/compute_provider.py").read_text()
    assert "20261109-0012-opaque-compute-providers.md" in specification
    for forbidden in ("Qwen", "llama.cpp", "transformers", "safetensors"):
        assert forbidden not in provider
    assert not (ROOT / "model-lock.json").exists()
    assert not (ROOT / "training-runtime").exists()
    endpoints = (ROOT / "ENDPOINTS.md").read_text()
    assert "discovery-cascade.md#операторский-поиск" in endpoints
    assert "`*`" in endpoints and "`?`" in endpoints
