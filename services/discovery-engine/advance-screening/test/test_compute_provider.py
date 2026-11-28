"""Opaque provider contract is exact and implementation-neutral."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from admission_fixtures import configure

from advance_screening.compute_provider import (
    OpaqueComputeProvider,
    ProviderClient,
    ProviderFailure,
    verify_release,
)
from advance_screening.events import digest, encode


def release(admission: str = "NOT_ADMITTED", *, semantic_version: int = 2) -> bytes:
    return encode(
        {
            "schema_version": 1,
            "owner": "advance-screening",
            "task": "SITE_RELEVANCE",
            "capabilities": ["INFERENCE"],
            "admission": admission,
            "admission_scopes": [],
            "semantic_contract_version": semantic_version,
        }
    )


def status(release_digest: str, **changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "schema_version": 1,
        "owner": "advance-screening",
        "task": "SITE_RELEVANCE",
        "release_digest": release_digest,
        "state": "READY",
        "blocker": None,
        "capabilities": ["INFERENCE"],
        "observed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    value.update(changes)
    return value


def client(monkeypatch: pytest.MonkeyPatch, release_digest: str) -> ProviderClient:
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    return ProviderClient(release_digest)


def test_release_contains_no_model_or_provider_selection() -> None:
    raw = release()
    value = verify_release(raw, digest(raw))
    assert value["task"] == "SITE_RELEVANCE"
    assert value["capabilities"] == ["INFERENCE"]
    for forbidden in ("model", "engine", "provider", "adapter", "prompt"):
        assert forbidden not in value


def test_release_rejects_provider_specific_fields() -> None:
    raw = encode(
        {
            "schema_version": 1,
            "owner": "advance-screening",
            "task": "SITE_RELEVANCE",
            "capabilities": ["INFERENCE"],
            "admission": "NOT_ADMITTED",
            "model": "forbidden",
        }
    )
    with pytest.raises(ProviderFailure, match="RELEASE_INVALID"):
        verify_release(raw, digest(raw))


def test_status_requires_exact_fresh_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_digest = "sha256:" + "a" * 64
    provider = client(monkeypatch, release_digest)
    monkeypatch.setattr(provider, "_request", Mock(return_value=status(release_digest)))
    assert provider.status()["state"] == "READY"
    stale = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    monkeypatch.setattr(
        provider,
        "_request",
        Mock(return_value=status(release_digest, observed_at=stale)),
    )
    with pytest.raises(ProviderFailure, match="STATUS_STALE"):
        provider.status()

    monkeypatch.setattr(
        provider,
        "_request",
        Mock(return_value=status(release_digest, observed_at="2026-11-09T12:00:00")),
    )
    with pytest.raises(ProviderFailure, match="STATUS_INVALID"):
        provider.status()


def test_https_requires_owner_local_client_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "https://compute.example")
    monkeypatch.delenv("AELEV_ASC_COMPUTE_CLIENT_SECRET_ROOT", raising=False)
    provider = ProviderClient("sha256:" + "a" * 64)
    with pytest.raises(ProviderFailure, match="CREDENTIALS_UNAVAILABLE"):
        provider.status()


def test_inference_uses_stable_task_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_digest = "sha256:" + "a" * 64
    provider = client(monkeypatch, release_digest)
    observed: list[tuple[str, bytes | None]] = []

    def request(path: str, body: bytes | None = None) -> dict[str, object]:
        observed.append((path, body))
        return {
            "schema_version": 1,
            "owner": "advance-screening",
            "task": "SITE_RELEVANCE",
            "request_id": "job:1",
            "release_digest": release_digest,
            "output": {
                "outcome": "REVIEW",
                "model_response": {},
                "reason_codes": ["QUALITY_NOT_ADMITTED"],
            },
        }

    monkeypatch.setattr(provider, "_request", request)
    output = provider.infer("job:1", {"documents": []})
    assert output["outcome"] == "REVIEW"
    assert observed[0][0] == "/v1/analyze"
    assert observed[0][1] is not None


def test_provider_loads_only_neutral_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = release()
    descriptor = tmp_path / "release.json"
    descriptor.write_bytes(raw)
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    provider = OpaqueComputeProvider(descriptor, digest(raw))
    assert provider.info == {
        "name": "opaque-provider",
        "version": digest(raw),
        "bundle_digest": digest(raw),
        "admission_status": "NOT_ADMITTED",
        "quality_admitted": False,
        "capabilities": ["INFERENCE"],
    }


def test_provider_cannot_grant_its_own_quality_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = release("QUALITY_ADMITTED")
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    monkeypatch.delenv("AELEV_ASC_COMPUTE_ADMISSION_FILE", raising=False)
    provider = OpaqueComputeProvider.selected(raw, digest(raw))
    monkeypatch.setattr(
        provider.client, "_request", Mock(return_value=status(digest(raw)))
    )
    assert provider.info["quality_admitted"] is False
    with pytest.raises(ProviderFailure, match="ADMISSION_MISSING"):
        provider.ready()


def test_owner_admission_preserves_descriptor_and_rejects_unvalidated_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = release(semantic_version=2)
    configure(tmp_path, monkeypatch, release=digest(raw))
    monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", "http://127.0.0.1:18485")
    provider = OpaqueComputeProvider.selected(raw, digest(raw))
    monkeypatch.setattr(
        provider.client, "_request", Mock(return_value=status(digest(raw)))
    )
    provider.ready()
    assert provider.info["quality_admitted"] is True
    assert provider.release["admission"] == "NOT_ADMITTED"
    with pytest.raises(ProviderFailure, match="SCOPE_MISMATCH"):
        provider.classify({"policy_ref": "unvalidated-policy"})
    (tmp_path / "owner-admission.json").unlink()
    with pytest.raises(ProviderFailure, match="ADMISSION_INVALID"):
        provider.ready()
    assert provider.info["quality_admitted"] is False
