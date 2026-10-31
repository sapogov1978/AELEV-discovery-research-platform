"""Only approved public leaves/reports cross the operator-to-runtime boundary."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
import test_installation_tls_staging as fixtures

from advance_screening import installation_certificate_delivery as delivery
from advance_screening.installation_material import verified_files

delivery_fixture = fixtures.delivery_fixture
INSTALLATION = fixtures.INSTALLATION


@pytest.fixture
def case(request: pytest.FixtureRequest, tmp_path: Path) -> dict[str, Any]:
    pki: dict[str, Any] = request.getfixturevalue("delivery_fixture")
    root = tmp_path / "renewal"
    root.mkdir(mode=0o700)
    return {**pki, "root": root}


def prepare(case: dict[str, Any], owner: str) -> tuple[dict[str, Any], dict[str, Any]]:
    status, roles = delivery.PROFILES[owner]
    (case["root"] / status).mkdir(mode=0o700)
    destinations: list[dict[str, Any]] = []
    certificates: list[dict[str, Any]] = []
    data: dict[str, Any] = {}
    entries: list[dict[str, Any]] = []
    for role in sorted(roles):
        data[role] = fixtures.prepare({**case, "root": case["root"] / role}, role)
        for filename in fixtures.staging.PAIRS[role]:
            name = (
                "client"
                if role == "database"
                else (
                    "runtime"
                    if role == "telemetry-client"
                    else filename.removesuffix(".crt")
                )
            )
            destinations.append(
                {
                    "id": name,
                    "role": role,
                    "file": filename,
                    "volume": "fixture_" + role,
                }
            )
            raw = data[role]["after"][filename]
            certificates.append(
                {
                    "id": name,
                    "certificate_base64": base64.b64encode(raw).decode(),
                    "issuer_certificate_base64": base64.b64encode(case["ca"]).decode(),
                }
            )
            entries.append(
                {
                    "id": name,
                    "healthy": True,
                    "certificate_sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
    report: dict[str, Any] = {
        "owner": owner,
        "schema_version": 1,
        "healthy": True,
        "code": (
            "PG_RENEWAL_READY"
            if owner.startswith("postgresql")
            else "TELEMETRY_RENEWAL_READY"
        ),
        "checked_at": time.time(),
    }
    if owner == "postgresql-client-renewal":
        report.update(certificate_sha256=entries[0]["certificate_sha256"])
    else:
        report.update(consumer_owner="advance-screening", certificates=entries)
    return {
        "owner": owner,
        "schema_version": 1,
        "consumer_owner": "advance-screening",
        "installation_id": INSTALLATION,
        "destinations": destinations,
        "report_destination": {
            "volume": "fixture_" + status,
            "role": status,
            "file": "status.json",
        },
        "report": report,
        "certificates": certificates,
    }, data


@pytest.mark.parametrize("owner", sorted(delivery.PROFILES))
def test_rotation_and_exact_repeat_keep_all_keys_and_trust(
    case: dict[str, Any], owner: str
) -> None:
    value, data = prepare(case, owner)
    before = {role: fixtures.snapshot(case["root"] / role) for role in data}
    result = delivery.run(value, case["root"])
    assert result["code"] == "CERTIFICATE_DELIVERY_VERIFIED"
    after = {role: fixtures.snapshot(case["root"] / role) for role in data}
    for role in data:
        for name in data[role]["after"].keys() - fixtures.staging.PAIRS[role].keys():
            assert before[role][name] == after[role][name]
        assert (
            verified_files(case["root"] / role, role, INSTALLATION)
            == data[role]["after"]
        )
    assert delivery.run(value, case["root"]) == result
    assert {role: fixtures.snapshot(case["root"] / role) for role in data} == after
    status = delivery.PROFILES[owner][0]
    assert (
        json.loads((case["root"] / status / "status.json").read_bytes())
        == value["report"]
    )


@pytest.mark.parametrize("owner", sorted(delivery.PROFILES))
def test_revoked_report_delivered_without_replacing_leaf(
    case: dict[str, Any], owner: str
) -> None:
    value, data = prepare(case, owner)
    before = {role: fixtures.snapshot(case["root"] / role) for role in data}
    value["report"].update(healthy=False)
    value["certificates"] = []
    result = delivery.run(value, case["root"])
    assert result["certificate_sha256"] == {}
    assert {role: fixtures.snapshot(case["root"] / role) for role in data} == before


@pytest.mark.parametrize(
    "defect",
    [
        "owner",
        "installation",
        "role",
        "report-role",
        "hash",
        "expired-report",
        "key",
        "issuer",
        "duplicate",
        "negative-leaf",
    ],
)
def test_invalid_input_never_changes_sql_material(
    case: dict[str, Any], defect: str
) -> None:
    value, _ = prepare(case, "postgresql-client-renewal")
    path = case["root"] / "database"
    if defect == "owner":
        value["consumer_owner"] = "foreign"
    elif defect == "installation":
        value["installation_id"] = "61b06836-d47b-4887-bd96-8da5e2b452a5"
    elif defect == "role":
        value["destinations"][0]["file"] = "client.key"
    elif defect == "report-role":
        value["report_destination"]["role"] = "database"
    elif defect == "hash":
        value["report"]["certificate_sha256"] = "a" * 64
    elif defect == "expired-report":
        value["report"]["checked_at"] -= 180
    elif defect == "key":
        (path / "client.key").write_bytes(b"changed")
    elif defect == "issuer":
        value["certificates"][0]["issuer_certificate_base64"] = base64.b64encode(
            case["private"]
        ).decode()
    elif defect == "duplicate":
        value["certificates"] *= 2
    elif defect == "negative-leaf":
        value["report"]["healthy"] = False
    before = fixtures.snapshot(path)
    with pytest.raises((ValueError, KeyError)):
        delivery.run(value, case["root"])
    assert fixtures.snapshot(path) == before


def test_old_report_cannot_overwrite_newer_status(case: dict[str, Any]) -> None:
    value, _ = prepare(case, "postgresql-client-renewal")
    original = copy.deepcopy(value)
    delivery.run(value, case["root"])
    original["report"]["checked_at"] -= 1
    with pytest.raises(ValueError):
        delivery.run(original, case["root"])


def test_lost_ack_replays_without_reissuing(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    value, _ = prepare(case, "postgresql-client-renewal")
    original = delivery.seed

    def stopped(*args: Any, **kwargs: Any) -> None:
        original(*args, **kwargs)
        raise OSError("isolated lost acknowledgment")

    monkeypatch.setattr(delivery, "seed", stopped)
    with pytest.raises(OSError):
        delivery.run(value, case["root"])
    monkeypatch.setattr(delivery, "seed", original)
    assert delivery.run(value, case["root"])["code"] == "CERTIFICATE_DELIVERY_VERIFIED"


@pytest.mark.parametrize("phase", ["pending", "file"])
@pytest.mark.parametrize("revoked", [False, True])
def test_next_cycle_recovers_interrupted_public_report(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch, phase: str, revoked: bool
) -> None:
    from advance_screening import installation_material as material

    value, _ = prepare(case, "postgresql-client-renewal")
    delivery.run(value, case["root"])
    value["report"]["checked_at"] = time.time()
    status = case["root"] / "sql-renewal-status"
    original = material.atomic

    def interrupted(path: Path, raw: bytes, *args: Any, **kwargs: Any) -> None:
        original(path, raw, *args, **kwargs)
        if path.parent == status and (
            phase == "file"
            and path.name == "status.json"
            or phase == "pending"
            and path.name == ".asc-material.json"
            and json.loads(raw).get("pending")
        ):
            raise OSError("isolated interruption")

    monkeypatch.setattr(material, "atomic", interrupted)
    with pytest.raises(OSError):
        delivery.run(value, case["root"])
    monkeypatch.setattr(material, "atomic", original)
    before = fixtures.snapshot(case["root"] / "database")
    value["report"]["checked_at"] = time.time()
    if revoked:
        value["report"].update(healthy=False, code="PG_RENEWAL_APPROVAL_REVOKED")
        value["certificates"] = []
    assert delivery.run(value, case["root"])["code"] == "CERTIFICATE_DELIVERY_VERIFIED"
    assert json.loads((status / "status.json").read_bytes()) == value["report"]
    assert fixtures.snapshot(case["root"] / "database") == before


def test_report_recovery_never_adopts_unknown_bytes(case: dict[str, Any]) -> None:
    value, _ = prepare(case, "postgresql-client-renewal")
    delivery.run(value, case["root"])
    status = case["root"] / "sql-renewal-status"
    marker = status / ".asc-material.json"
    saved = json.loads(marker.read_bytes())
    saved["pending"] = {"status.json": "a" * 64}
    marker.write_text(json.dumps(saved))
    corrupted = {**value["report"], "code": "PG_RENEWAL_UNEXPECTED"}
    (status / "status.json").write_bytes(delivery.encoded(corrupted))
    before = fixtures.snapshot(status)
    value["report"]["checked_at"] = time.time()
    with pytest.raises(ValueError, match="MANAGED_MATERIAL_CHANGED"):
        delivery.run(value, case["root"])
    assert fixtures.snapshot(status) == before


def test_report_recovery_cannot_supersede_credentials(case: dict[str, Any]) -> None:
    from advance_screening import installation_material as material

    _, data = prepare(case, "postgresql-client-renewal")
    path = case["root"] / "database"
    before = fixtures.snapshot(path)
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        material.seed(
            path,
            fixtures.bundle(INSTALLATION, "database", data["database"]["before"]),
            replace=True,
            refresh_status=True,
        )
    assert fixtures.snapshot(path) == before
