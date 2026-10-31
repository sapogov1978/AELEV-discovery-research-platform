"""Sealed release generation tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from asc_host_release import ALLOWED_SERVICES, publish

INSTALLATION = "b378cd34-8298-4a51-b7f4-f480eec52bef"
PROJECT = "aelev-discovery-engine"
OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64


def fixture(root: Path) -> None:
    runtime = root / "runtime" / "old"
    runtime.mkdir(parents=True)
    recipe = {
        "name": PROJECT,
        "services": {
            name: {
                "image": OLD,
                "environment": (
                    {
                        "AELEV_ASC_PRESENTATION_UI_IDENTITY_URL": "https://keycloak:8443",
                        "AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION": "8",
                    }
                    if name == "advance-screening-status-publisher"
                    else {}
                ),
                "extra_hosts": {"postgresql-1": "host-gateway"},
                "labels": {
                    "io.aelev.owner": "advance-screening",
                    "io.aelev.installation": INSTALLATION,
                    "io.aelev.project": PROJECT,
                },
            }
            for name in ALLOWED_SERVICES
        },
    }
    (runtime / "runtime.compose.json").write_text(json.dumps(recipe))
    (root / ".env").write_text(
        "AELEV_ASC_COMPOSE_PROJECT=aelev-discovery-engine\n"
        "AELEV_ASC_DEPLOYMENT_COMPOSE_FILE='./runtime/old/runtime.compose.json'\n"
        "AELEV_ASC_PRESENTATION_UI_IDENTITY_URL=https://keycloak:18443\n"
        "AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION=9\n"
    )
    os.chmod(root / ".env", 0o600)


def test_publishes_one_repeatable_generation_and_preserves_source(
    tmp_path: Path,
) -> None:
    fixture(tmp_path)
    source = (tmp_path / "runtime" / "old" / "runtime.compose.json").read_bytes()
    first = publish(
        tmp_path,
        project=PROJECT,
        installation_id=INSTALLATION,
        image=NEW,
        services=ALLOWED_SERVICES,
    )
    second = publish(
        tmp_path,
        project=PROJECT,
        installation_id=INSTALLATION,
        image=NEW,
        services=ALLOWED_SERVICES,
    )
    assert first == second
    assert (
        tmp_path / "runtime" / "old" / "runtime.compose.json"
    ).read_bytes() == source
    selected = tmp_path / str(first["relative"])
    model = json.loads(selected.read_bytes())
    for name in ALLOWED_SERVICES:
        assert model["services"][name]["image"] == NEW
        assert (
            model["services"][name]["labels"]["io.aelev.release-generation"]
            == first["generation"]
        )
    status = model["services"]["advance-screening-status-publisher"]
    assert status["environment"]["AELEV_ASC_PRESENTATION_UI_IDENTITY_URL"] == (
        "https://keycloak:18443"
    )
    assert status["environment"]["AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION"] == (
        "9"
    )
    assert status["extra_hosts"]["host.docker.internal"] == "host-gateway"
    assert status["extra_hosts"]["keycloak"] == "host-gateway"


def test_rejects_wider_service_scope(tmp_path: Path) -> None:
    fixture(tmp_path)
    with pytest.raises(ValueError, match="ASC_RELEASE_SCOPE_INVALID"):
        publish(
            tmp_path,
            project=PROJECT,
            installation_id=INSTALLATION,
            image=NEW,
            services=frozenset({"advance-screening-worker"}),
        )
