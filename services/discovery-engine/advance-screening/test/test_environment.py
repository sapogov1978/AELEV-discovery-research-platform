from pathlib import Path

import pytest

from advance_screening.environment import environment_value, require_setting
from advance_screening.runtime import database_url


@pytest.mark.parametrize("legacy_name", ["AELEV_STAGE_MODE", "AELEV_ASS_MODE"])
def test_configuration_has_one_prefix(legacy_name: str) -> None:
    assert (
        environment_value({"AELEV_ASC_MODE": "PREVIEW"}, "AELEV_ASC_MODE") == "PREVIEW"
    )
    with pytest.raises(ValueError):
        environment_value({legacy_name: "ACTIVE"}, legacy_name)


def test_file_secret_conflict_and_safe_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "url"
    secret.write_text("postgresql+psycopg://private-value")
    monkeypatch.setenv("AELEV_ASC_DATABASE_URL_FILE", str(secret))
    assert require_setting("AELEV_ASC_DATABASE_URL").endswith("private-value")
    monkeypatch.setenv("AELEV_ASC_DATABASE_URL", "other-private-value")
    with pytest.raises(RuntimeError, match="set only one") as error:
        require_setting("AELEV_ASC_DATABASE_URL")
    assert "private-value" not in str(error.value)


def test_database_tls_cannot_be_silently_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AELEV_ASC_DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv(
        "AELEV_ASC_DATABASE_URL",
        "postgresql+psycopg://example.invalid/db?sslmode=require",
    )
    with pytest.raises(RuntimeError, match="VERIFY_FULL"):
        database_url()
