"""Runtime SQL cannot downgrade TLS or acquire a sibling owner's credentials."""

from pathlib import Path

import pytest

from deep_screening.database import database_url, validate_database_url

URL = (
    "postgresql+psycopg://deep_screening:synthetic@/deep_screening"
    "?host=postgresql-1,postgresql-2,postgresql-3&port=15432,25432,35432"
    "&target_session_attrs=read-write&sslmode=verify-full"
    "&sslrootcert=/run/secrets/database/ca.crt"
    "&sslcert=/run/secrets/database/client.crt&sslkey=/run/secrets/database/client.key"
)


def test_owned_verified_multihost_url_is_preserved() -> None:
    assert validate_database_url(URL) == URL


@pytest.mark.parametrize("mode", ["disable", "prefer", "require", "verify-ca", ""])
def test_tls_downgrade_is_rejected(mode: str) -> None:
    with pytest.raises(ValueError, match="VERIFY_FULL_REQUIRED"):
        validate_database_url(URL.replace("sslmode=verify-full", "sslmode=" + mode))


@pytest.mark.parametrize(
    "value",
    [
        URL + "&sslmode=verify-full",
        URL + "&sslmode=disable",
    ],
)
def test_ambiguous_tls_mode_is_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="VERIFY_FULL_REQUIRED"):
        validate_database_url(value)


@pytest.mark.parametrize(
    "value",
    [
        URL.replace("deep_screening:synthetic", "foreign:synthetic"),
        URL.replace("@/deep_screening", "@/foreign"),
        URL.replace("postgresql+psycopg:", "postgresql:"),
        URL + "#fragment",
        URL + "\n",
    ],
)
def test_foreign_or_invalid_url_is_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="URL_INVALID"):
        validate_database_url(value)


@pytest.mark.parametrize("key", ["sslcert", "sslkey", "sslrootcert"])
def test_other_owner_tls_paths_are_rejected(key: str) -> None:
    prefix = "&" + key + "=/run/secrets/database/"
    with pytest.raises(ValueError, match="OWNER_TLS_FILES_REQUIRED"):
        validate_database_url(URL.replace(prefix, "&" + key + "=/run/foreign/"))


def test_writer_selection_is_mandatory() -> None:
    with pytest.raises(ValueError, match="WRITER_SELECTION_REQUIRED"):
        validate_database_url(
            URL.replace("target_session_attrs=read-write", "target_session_attrs=any")
        )


def test_file_precedes_direct_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "url"
    path.write_text(URL + "\n")
    monkeypatch.setenv("AELEV_DSS_DATABASE_URL_FILE", str(path))
    monkeypatch.setenv("AELEV_DSS_DATABASE_URL", "invalid")
    assert database_url() == URL


def test_missing_file_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AELEV_DSS_DATABASE_URL_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("AELEV_DSS_DATABASE_URL", URL)
    with pytest.raises(ValueError, match="CREDENTIALS_UNAVAILABLE"):
        database_url()


def test_legacy_password_does_not_create_an_unverified_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    password = tmp_path / "password"
    password.write_text("synthetic")
    monkeypatch.delenv("AELEV_DSS_DATABASE_URL_FILE", raising=False)
    monkeypatch.delenv("AELEV_DSS_DATABASE_URL", raising=False)
    monkeypatch.setenv("AELEV_DSS_DATABASE_PASSWORD_FILE", str(password))
    with pytest.raises(ValueError, match="URL_INVALID"):
        database_url()
