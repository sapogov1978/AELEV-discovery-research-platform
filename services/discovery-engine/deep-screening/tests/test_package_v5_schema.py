"""Validate actual owner-emitted V5 packets; no schema fetch or model call."""

from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path
from typing import Any, NoReturn, cast
from urllib.parse import urljoin
from uuid import uuid4

import pytest
from admission_fixtures import RELEASE
from semantic_fixtures import model_output
from sqlalchemy import text
from test_research_storage import ready

from deep_screening.contracts import (
    PACKAGE_REVOKED_TYPE,
    PACKAGE_TYPE,
    REVOKED_TYPE,
    SEMANTIC_PROFILE,
    digest,
    encode,
    validate_model_output,
)
from deep_screening.research import Document, ResearchResult, verify_evidence
from deep_screening.storage import Repository

jsonschema = importlib.import_module("jsonschema")
referencing = importlib.import_module("referencing")
CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
SCHEMA = json.loads((CONTRACTS / "sensor-surface-package-v5.schema.json").read_text())


def validator() -> Any:
    def reject_remote(uri: str) -> NoReturn:
        pytest.fail("Schema reference was not supplied locally: " + uri)

    semantic = json.loads((CONTRACTS / "sensor-surface-evidence-v2.json").read_text())
    registry = referencing.Registry(retrieve=reject_remote).with_resource(
        urljoin(SCHEMA["$id"], "sensor-surface-evidence-v2.json"),
        referencing.Resource.from_contents(semantic),
    )
    return jsonschema.Draft202012Validator(
        SCHEMA, registry=registry, format_checker=jsonschema.FormatChecker()
    )


def emitted_packets(
    repository: Repository, role: str = "SENSOR"
) -> list[dict[str, Any]]:
    """Exercise genuine completion and upstream-revocation emitters on test_dss."""
    ready(repository)
    lease = repository.claim("synthetic-schema-worker", require_subject=True)
    assert lease is not None
    document = Document(
        url=lease.target_url,
        status=200,
        content_digest=digest(b"synthetic observed material"),
        text="Synthetic observed material, not real model-quality evidence.",
        links=(),
    )
    result = validate_model_output(
        model_output(
            {"url": document.url, "content_digest": document.content_digest}, role
        ),
        site_url=lease.target_url,
        semantic_profile=SEMANTIC_PROFILE,
    )
    research = ResearchResult(
        documents=(document,),
        candidate_count=1,
        budget_exhausted=False,
        semantic_profile=SEMANTIC_PROFILE,
    )
    verify_evidence(result, research)
    repository.complete(
        lease,
        result,
        coverage=research.coverage(cast(str, result["unknown_scope"])),
        model_release_digest=RELEASE,
        instruction_digest=digest(b"synthetic instruction"),
    )
    assert repository.ingest(
        encode(
            {
                "specversion": "1.0",
                "id": str(uuid4()),
                "source": "urn:aelev:advance-screening",
                "type": REVOKED_TYPE,
                "subject": lease.site_id,
                "data": {
                    "acceptance_id": lease.acceptance_id,
                    "site_id": lease.site_id,
                    "policy_ref": lease.policy_ref,
                    "reason": "UPSTREAM_INTENT_CANCELLED",
                },
            }
        )
    )
    with repository.engine.connect() as connection:
        rows = connection.execute(text("SELECT payload FROM deep_outbox")).scalars()
        return [json.loads(bytes(row)) for row in rows]


def test_schema_is_valid_and_candidate_contract_is_referenced() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    candidate = SCHEMA["$defs"]["published_data"]["properties"]["candidates"]["items"]
    assert candidate == {"$ref": "#/$defs/wire_candidate"}
    points = SCHEMA["$defs"]["wire_candidate"]["properties"]["access_points"]
    assert points == {
        "$ref": (
            "sensor-surface-evidence-v2.json"
            "#/$defs/output/properties/candidates/items/properties/access_points"
        )
    }


@pytest.mark.parametrize("role", ["SENSOR", "ACTOR", "BOTH"])
def test_actual_publication_and_revocation_match_v5(
    repository: Repository, role: str
) -> None:
    packets = emitted_packets(repository, role)
    assert {p["type"] for p in packets} == {PACKAGE_TYPE, PACKAGE_REVOKED_TYPE}
    check = validator()
    for packet in packets:
        check.validate(packet)
        assert packet["data"]["schema_version"] == "5.0.0"
    publication = next(p for p in packets if p["type"] == PACKAGE_TYPE)
    revocation = next(p for p in packets if p["type"] == PACKAGE_REVOKED_TYPE)
    assert publication["subject"] == revocation["subject"]
    assert publication["data"]["package_id"] == revocation["data"]["package_id"]
    point = publication["data"]["candidates"][0]
    assert set(point) == {
        "candidate_id",
        "seed_url",
        "description",
        "grouping_basis",
        "access_points",
    }
    assert point["grouping_basis"] == "MODEL_HYPOTHESIS"


def test_wire_candidate_requires_owner_identity_and_excludes_internal_position(
    repository: Repository,
) -> None:
    original = next(p for p in emitted_packets(repository) if p["type"] == PACKAGE_TYPE)
    check = validator()
    for field in ("candidate_id", "grouping_basis"):
        invalid = copy.deepcopy(original)
        del invalid["data"]["candidates"][0][field]
        with pytest.raises(jsonschema.ValidationError):
            check.validate(invalid)
    invalid = copy.deepcopy(original)
    invalid["data"]["candidates"][0]["position"] = 0
    with pytest.raises(jsonschema.ValidationError):
        check.validate(invalid)


def test_v5_schema_refuses_legacy_and_missing_typed_proof(
    repository: Repository,
) -> None:
    original = next(p for p in emitted_packets(repository) if p["type"] == PACKAGE_TYPE)
    check = validator()
    variants: list[dict[str, Any]] = []
    legacy = copy.deepcopy(original)
    legacy["type"] = "com.aelev.sensor-surface-package-published.v4"
    legacy["data"]["schema_version"] = "4.0.0"
    variants.append(legacy)
    wrong_version = copy.deepcopy(original)
    wrong_version["data"]["schema_version"] = "4.0.0"
    variants.append(wrong_version)
    for field in ("role", "proofs"):
        missing = copy.deepcopy(original)
        del missing["data"]["candidates"][0]["access_points"][0][field]
        variants.append(missing)
    empty_proofs = copy.deepcopy(original)
    empty_proofs["data"]["candidates"][0]["access_points"][0]["proofs"] = []
    variants.append(empty_proofs)
    for invalid in variants:
        with pytest.raises(jsonschema.ValidationError):
            check.validate(invalid)


def test_v5_schema_refuses_foreign_owner_and_extra_wire_fields(
    repository: Repository,
) -> None:
    packets = emitted_packets(repository)
    check = validator()
    for original in packets:
        foreign = copy.deepcopy(original)
        foreign["source"] = "urn:aelev:foreign-owner"
        with pytest.raises(jsonschema.ValidationError):
            check.validate(foreign)
        extra = copy.deepcopy(original)
        extra["data"]["model_prompt"] = "Not part of the Kafka contract"
        with pytest.raises(jsonschema.ValidationError):
            check.validate(extra)
