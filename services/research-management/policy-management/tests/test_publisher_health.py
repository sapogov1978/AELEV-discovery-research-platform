"""The owner selects the immutable standalone publisher heartbeat probe."""

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_publisher_uses_the_exact_released_local_probe() -> None:
    wheel = ROOT / "vendor/aelev_platform_ui_client-1.1.1-py3-none-any.whl"
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == (
        "6137c8f99afcbf317f9313b4ea739490564c8fe3a68892a811d323b0e29fb61b"
    )
    assert wheel.name in (ROOT / "pyproject.toml").read_text()
    assert (
        "aelev_platform_ui_client/health.py ./publisher-health.py"
        in (ROOT / "Dockerfile").read_text()
    )
    compose = (ROOT / "compose.yml").read_text()
    assert (
        'test: ["CMD", "python", "-S", "/opt/aelev/publisher-health.py", '
        '"AELEV_PMS_PRESENTATION_"]'
    ) in compose
    assert '"policy_management.status_publisher", "health"' not in compose


def test_only_publisher_can_select_an_independent_image() -> None:
    compose = (ROOT / "compose.yml").read_text()
    publisher = compose.split("  policy-management-status-publisher:", 1)[1].split(
        "\n  policy-management-status-provision:", 1
    )[0]
    assert (
        "image: ${AELEV_PMS_STATUS_IMAGE:-${AELEV_PMS_IMAGE:?set exact PMS image}}"
        in publisher
    )
    assert compose.count("AELEV_PMS_STATUS_IMAGE") == 1
