"""Public UI configuration is rendered, not baked into a machine-specific image."""

import json
from pathlib import Path

import pytest

from advance_screening.installation_ui import render_ui

SERVICE = Path(__file__).resolve().parents[1]
VALUES = {
    "AELEV_ASC_UI_IDENTITY_URL": "https://identity.example/auth",
    "AELEV_ASC_PLATFORM_UI_ORIGIN": "https://platform.example",
    "AELEV_ASC_UI_IDENTITY_REALM": "aelev",
    "AELEV_ASC_UI_OIDC_CLIENT_ID": "advance-screening-ui",
}


def test_public_config_and_csp_share_exact_origins(tmp_path: Path) -> None:
    template = (SERVICE / "ui/nginx.conf").read_text()
    render_ui(VALUES, tmp_path, template)
    config = json.loads((tmp_path / "public/runtime-config.json").read_bytes())
    assert config["keycloak_url"] == "https://identity.example/auth"
    nginx = (tmp_path / "nginx/default.conf").read_text()
    assert "connect-src 'self' https://identity.example;" in nginx
    assert "frame-ancestors https://platform.example" in nginx
    assert "__KEYCLOAK_ORIGIN__" not in nginx
    assert "runtime-config.json" in nginx
    render_ui(VALUES, tmp_path, template)
    assert json.loads((tmp_path / "public/runtime-config.json").read_bytes()) == config


@pytest.mark.parametrize(
    "name,value",
    [
        ("AELEV_ASC_UI_IDENTITY_URL", "https://identity.example;bad"),
        ("AELEV_ASC_UI_IDENTITY_URL", "http://identity.example"),
        ("AELEV_ASC_UI_IDENTITY_URL", "https://user@identity.example"),
        ("AELEV_ASC_UI_IDENTITY_URL", "https://identity.example/#fragment"),
        ("AELEV_ASC_PLATFORM_UI_ORIGIN", "https://platform.example/path"),
        ("AELEV_ASC_UI_IDENTITY_REALM", "../other"),
    ],
)
def test_bad_public_configuration_is_not_persisted(
    tmp_path: Path, name: str, value: str
) -> None:
    with pytest.raises(ValueError, match="ASC_UI_CONFIG_"):
        render_ui(
            {**VALUES, name: value}, tmp_path, (SERVICE / "ui/nginx.conf").read_text()
        )
    assert not (tmp_path / "public/runtime-config.json").exists()
