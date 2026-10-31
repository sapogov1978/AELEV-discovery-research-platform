"""Real HTTPS pairing between separate directories with no shared private keys."""

import json
import threading
from pathlib import Path

import pytest

from advance_screening.installation_client import join, reserve_root
from advance_screening.installation_pairing import control
from advance_screening.installation_server import EnrollmentServer


def plan(**changes: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "owner": "advance-screening",
        "environment": "test",
        "installation_id": "own-installation",
        "enrollment_url": "https://127.0.0.1:18191",
        "compute_url": "https://gpu.example.test:18190",
        **changes,
    }


def test_production_does_not_create_a_self_signed_issuer(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="PRODUCTION_PKI_REQUIRED"):
        control(
            plan(environment="production"), tmp_path / "operator", tmp_path / "client"
        )
    assert not (tmp_path / "operator").exists()
    assert not (tmp_path / "client").exists()


def test_control_rejects_overlapping_operator_and_runtime_roots(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="OPERATOR_VOLUME_MUST_BE_SEPARATE"):
        control(plan(), tmp_path, tmp_path / "client")


def test_unknown_or_different_role_volumes_are_not_adopted(tmp_path: Path) -> None:
    root = tmp_path / "owned"
    reserve_root(root, "control-client", "own-installation")
    with pytest.raises(ValueError, match="VOLUME_ROLE_MISMATCH"):
        reserve_root(root, "compute", "own-installation")
    with pytest.raises(ValueError, match="VOLUME_ROLE_MISMATCH"):
        reserve_root(root, "control-client", "different")
    unknown = tmp_path / "unknown"
    unknown.mkdir()
    (unknown / "data").write_text("existing data")
    with pytest.raises(ValueError, match="FOREIGN_INSTALL_DIRECTORY"):
        reserve_root(unknown, "compute", "own-installation")
    assert (unknown / "data").read_text() == "existing data"


def test_https_pairing_survives_repeat_without_exporting_private_keys(
    tmp_path: Path,
) -> None:
    operator, client, compute = (
        tmp_path / "operator",
        tmp_path / "client",
        tmp_path / "compute",
    )
    control(plan(), operator, client)
    before_client = (client / "qwen/client.key").read_bytes()
    before_ca = (operator / "issuer/ca.key").read_bytes()
    control(plan(), operator, client)
    assert (client / "qwen/client.key").read_bytes() == before_client
    assert (operator / "issuer/ca.key").read_bytes() == before_ca
    assert not (client / "issuer").exists()
    with EnrollmentServer(("127.0.0.1", 0), operator) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        # Test sockets use an ephemeral port; DNS/IP trust remains unchanged.
        invitation = json.loads((operator / "invitation.json").read_bytes())
        invitation["enrollment_url"] = f"https://127.0.0.1:{server.server_port}"
        initial = tmp_path / "initial-invitation.json"
        initial.write_text(json.dumps(invitation))
        initial.chmod(0o600)
        try:
            enrolled = join(initial, compute)
            before_server = (compute / "tls/server.key").read_bytes()
            before_agent = (compute / "registration/client.key").read_bytes()
            assert join(initial, compute) == enrolled
            assert (compute / "tls/server.key").read_bytes() == before_server
            assert (compute / "registration/client.key").read_bytes() == before_agent
            assert before_server not in {before_client, before_ca}
            assert before_agent not in {before_client, before_ca, before_server}
            for root in (operator, client):
                assert not any(
                    path.read_bytes() in {before_server, before_agent}
                    for path in root.rglob("*.key")
                )
            for path in compute.rglob("*.json"):
                assert invitation["token"] not in path.read_text()
            receipt = json.loads((operator / "enrollment.json").read_bytes())["receipt"]
            assert "PRIVATE KEY" not in json.dumps(receipt)
        finally:
            server.shutdown()
            thread.join(timeout=5)
