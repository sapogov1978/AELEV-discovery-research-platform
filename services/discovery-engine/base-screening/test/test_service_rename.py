# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from base_screening.environment import (
    environment_value,
    getenv,
    require_environment,
    require_setting,
)
from base_screening.runtime import _required, _validate_api_identity


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "default"),
        ({"AELEV_BSS_TIMEOUT_SECONDS": "9"}, "9"),
        ({"AELEV_BSS_TIMEOUT_SECONDS": ""}, ""),
    ],
)
def test_owner_environment_reads_only_exact_prefix(
    values: Mapping[str, str], expected: str
) -> None:
    assert environment_value(values, "AELEV_BSS_TIMEOUT_SECONDS", "default") == expected


def test_owner_environment_reads_live_environment_not_an_import_time_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "AELEV_BSS_SERVICE_RENAME_TEST"
    monkeypatch.delenv(name, raising=False)
    assert getenv(name) is None
    monkeypatch.setenv(name, "new")
    assert require_environment(name) == "new"
    monkeypatch.setenv(name, "")
    assert require_environment(name) == ""


def test_direct_and_file_configuration_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "AELEV_BSS_SERVICE_RENAME_SECRET"
    monkeypatch.setenv(name, "must-not-be-exposed")
    monkeypatch.setenv("AELEV_BSS_SERVICE_RENAME_SECRET_FILE", "/unused-secret")
    with pytest.raises(RuntimeError) as error:
        _required(name)
    assert "must-not-be-exposed" not in str(error.value)
    assert "/unused-secret" not in str(error.value)


def test_file_backed_owner_setting_is_shared_with_migrations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    name = "AELEV_BSS_DATABASE_URL"
    secret = tmp_path / "url"
    secret.write_text("postgresql+psycopg://owner@/database", encoding="utf-8")
    monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(name + "_FILE", str(secret))
    assert require_setting(name) == "postgresql+psycopg://owner@/database"


def test_production_keeps_one_exact_api_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_ENVIRONMENT", "production")
    _validate_api_identity(
        "https://identity.example/realm",
        "https://identity.example/keys",
        "base-screening",
        ("https://operator.example",),
    )
    with pytest.raises(RuntimeError):
        _validate_api_identity(
            "https://identity.example/realm",
            "https://identity.example/keys",
            "web-discovery-crawler",
            ("https://operator.example",),
        )


def test_foreign_prefix_is_rejected() -> None:
    with pytest.raises(ValueError, match="AELEV_BSS_"):
        environment_value({}, "AELEV_CRAWLER_TIMEOUT_SECONDS", "7")
