from __future__ import annotations

import hashlib
import json

import pytest

from deep_screening_remote_pilot.contract import (
    ContractError,
    provider_payload,
    sanitize_model_input,
    validate_provider_output,
)


def model_input(
    text: str = "Public research desk. editor@example.com +1 555 123 4567",
) -> dict[str, object]:
    instruction = "Find evidenced sensor surfaces."
    return {
        "schema_version": 1,
        "target_url": "https://example.com/research/",
        "instruction": instruction,
        "instruction_digest": "sha256:"
        + hashlib.sha256(instruction.encode()).hexdigest(),
        "documents": [
            {
                "url": "https://example.com/research/",
                "status": 200,
                "content_digest": "sha256:" + "b" * 64,
                "text": text,
                "links": [
                    "https://example.com/research/publications",
                    "https://example.com/sports",
                    "https://example.com/research/private?token=value",
                ],
            }
        ],
        "limits": {
            "maximum_pages": 8,
            "maximum_depth": 1,
            "maximum_bytes_per_page": 131072,
            "exact_target_only": True,
        },
        "operator_selection": {
            "verdict": "SUITABLE",
            "decision_id": "private-decision-id",
            "guidance": {
                "notes": "private operator note",
                "urls": [
                    {
                        "url": "https://example.com/research/publications",
                        "description": "private description",
                    }
                ],
            },
        },
    }


def test_disclosure_boundary_redacts_personal_data_and_operator_prose() -> None:
    value = sanitize_model_input(model_input())
    document = value["documents"][0]  # type: ignore[index]
    assert document["text"] == (  # type: ignore[index]
        "Public research desk. [REDACTED_EMAIL] [REDACTED_PHONE]"
    )
    assert document["links"] == ["https://example.com/research/publications"]  # type: ignore[index]
    assert value["operator_selection"] == {
        "verdict": "SUITABLE",
        "guidance": {"urls": [{"url": "https://example.com/research/publications"}]},
    }
    assert "instruction" not in value
    assert value["instruction_digest"] == model_input()["instruction_digest"]
    assert "private operator note" not in json.dumps(value)


def test_secret_like_document_is_rejected_before_disclosure() -> None:
    with pytest.raises(ContractError, match="SECRET_DETECTED"):
        sanitize_model_input(model_input("api_key=super-secret-value"))


def test_limits_and_non_public_hosts_are_closed_before_disclosure() -> None:
    value = model_input()
    value["limits"] = {"maximum_pages": 8, "private_note": "do not disclose"}
    with pytest.raises(ContractError, match="LIMITS_INVALID"):
        sanitize_model_input(value)
    value = model_input()
    value["target_url"] = "https://service.internal/research/"
    with pytest.raises(ContractError, match="TARGET_URL_INVALID"):
        sanitize_model_input(value)


def test_provider_result_requires_observed_evidence_and_target_boundary() -> None:
    value = sanitize_model_input(model_input())
    result = {
        "decision": "SUITABLE",
        "candidates": [
            {
                "seed_url": "https://example.com/research/publications",
                "description": "Public updates",
                "access_points": [
                    {
                        "url": "https://example.com/research/publications",
                        "description": "Public updates feed",
                        "evidence_url": "https://example.com/research/",
                        "evidence_digest": "sha256:" + "b" * 64,
                    }
                ],
            }
        ],
        "unknown_scope": "Only the supplied pages were inspected.",
    }
    assert validate_provider_output(result, value) == result
    result["candidates"][0]["access_points"][0]["evidence_digest"] = (  # type: ignore[index]
        "sha256:" + "c" * 64
    )
    with pytest.raises(ContractError, match="EVIDENCE_NOT_OBSERVED"):
        validate_provider_output(result, value)


def test_provider_request_fixes_snapshot_reasoning_and_strict_schema() -> None:
    payload = json.loads(provider_payload(sanitize_model_input(model_input()), 32768))
    assert payload["model"] == "qwen3.8-max-0902"
    assert payload["reasoning"] == {"effort": "xhigh"}
    assert payload["text"]["format"]["json_schema"]["strict"] is True
    assert payload["max_output_tokens"] == 32768
    assert "tools" not in payload
