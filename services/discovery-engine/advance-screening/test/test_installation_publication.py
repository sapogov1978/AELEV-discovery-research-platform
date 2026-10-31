"""A publication export requires the real completed owner retirement chain."""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import pytest
from test_installation_activation import fixture as activation_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture
from test_installation_retirement import fixture as retirement_fixture
from test_installation_retirement import run as retire

from advance_screening import installation_publication as publication
from advance_screening.installation_files import atomic

_REGISTERED = (activation_fixture, lifecycle_fixture, retirement_fixture)


def run(data: dict[str, Any]) -> dict[str, Any]:
    return publication.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "publication-prepare",
            "activation": data["document"],
            "receipt": data["receipt"],
        },
        data["docker"],
        "test-engine",
        data["root"],
    )


@pytest.fixture
def fixture(request: pytest.FixtureRequest) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("retirement_fixture")
    retire(data)
    data["docker"].recipe_hashes.return_value = {
        service: "a" * 64 for service in data["actors"][0].recipe["services"]
    }
    return data


def test_export_is_the_same_sealed_recipe_without_container_mutations(
    fixture: dict[str, Any],
) -> None:
    before = (
        list(fixture["events"]),
        list(fixture["removes"]),
        list(fixture["log_calls"]),
    )
    value = run(fixture)
    raw = base64.b64decode(value["recipe_base64"], validate=True)
    assert raw == fixture["actors"][0].path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == value["recipe_sha256"]
    assert value["predecessors_removed"] and value["recovery_transferred"]
    assert not value["installation_ready"] and not value["queue_resumed"]
    assert run(fixture) == value
    assert before == (fixture["events"], fixture["removes"], fixture["log_calls"])


def test_missing_retirement_result_cannot_complete_removal(
    retirement_fixture: dict[str, Any],
) -> None:
    data = retirement_fixture
    with pytest.raises(FileNotFoundError):
        run(data)
    assert data["removes"] == []


def test_changed_retirement_proof_closes_export(fixture: dict[str, Any]) -> None:
    actor = fixture["actors"][0]
    atomic(actor.root / "retirement-result.json", b"{}")
    with pytest.raises(ValueError, match="PUBLICATION_RETIREMENT_CHANGED"):
        run(fixture)


def test_incomplete_service_hashes_close_export(fixture: dict[str, Any]) -> None:
    fixture["docker"].recipe_hashes.return_value = {}
    with pytest.raises(ValueError, match="PUBLICATION_SERVICE_HASHES_INVALID"):
        run(fixture)


def test_lost_old_image_closes_export(fixture: dict[str, Any]) -> None:
    original = fixture["docker"].inspect.side_effect
    old_image = next(iter(fixture["old"].values()))["image_id"]

    def inspect(kind: str, name: str) -> Any:
        if kind == "image" and name == old_image:
            return None
        return original(kind, name)

    fixture["docker"].inspect.side_effect = inspect
    with pytest.raises(ValueError, match="ROLLBACK_IMAGE_MISSING"):
        run(fixture)
