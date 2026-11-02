"""Software protocol checks, not semantic quality labels or model admission."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from runtime_fixtures import context

from advance_screening import confidence_profile, qwen, relevance_profile, site_gateway
from advance_screening.events import digest, encode
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen_release import release
from advance_screening.site_material import Response


@pytest.fixture
def screener(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> qwen.QwenScreener:
    source = json.loads(
        (Path(__file__).resolve().parents[1] / "model-lock.json").read_text()
    )
    monkeypatch.setattr(
        qwen,
        "MODEL_LOCK",
        Path(__file__).resolve().parents[1] / "model-lock.json",
    )
    installed = {
        "owner": "advance-screening",
        "model_digest": source["models"][0]["sha256"],
        "binary_digest": "test-engine",
    }
    package = release(source, installed)
    path = tmp_path / "release.json"
    path.write_bytes(encode(package))
    fake = Mock(root=tmp_path, attempts=[])

    def client_factory(_root: Path, _model: str) -> Mock:
        return fake

    monkeypatch.setattr(qwen, "ModelClient", client_factory)
    (tmp_path / "status.json").write_text(
        json.dumps(
            {
                "owner": "advance-screening",
                "model_digest": installed["model_digest"],
                "engine_digest": installed["binary_digest"],
                "state": "READY",
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )
    )
    return qwen.QwenScreener(path, digest(path.read_bytes()))


def test_model_description_uses_the_exact_weight_source(
    screener: qwen.QwenScreener, tmp_path: Path
) -> None:
    assert screener.info["name"] == "Qwen/Qwen3-8B"
    assert screener.info["quantization"] == "Q4_K_M"
    assert qwen.model_quantization(screener.release, tmp_path / "missing") is None
    source = json.loads(qwen.MODEL_LOCK.read_bytes())
    path = tmp_path / "source.json"
    path.write_bytes(encode(source))
    assert qwen.model_quantization(screener.release, path) == "Q4_K_M"
    source["models"][0]["file"] = "Qwen3-8B-Q8_0.gguf"
    path.write_bytes(encode(source))
    assert qwen.model_quantization(screener.release, path) is None
    changed = {**screener.release, "source_lock_digest": digest(encode(source))}
    assert qwen.model_quantization(changed, path) == "Q8_0"
    changed["model_sha256"] = "different-weights"
    assert qwen.model_quantization(changed, path) is None


def test_admitted_release_describes_its_exact_adapter_and_policy(
    screener: qwen.QwenScreener,
) -> None:
    package = {
        **screener.release,
        "schema_version": "QWEN3_SITE_V4",
        "admission": "QUALITY_ADMITTED",
        "routing_policy": relevance_profile.ADMITTED_POLICY,
        "prompt_digest": digest(relevance_profile.SYSTEM.encode()),
        "adapter_sha256": "a" * 64,
        "admission_scopes": [{"profile_ref": "own-profile", "language": "en"}],
    }
    raw = encode(package)
    selected = qwen.QwenScreener.selected(raw, digest(raw))
    assert selected.info["quality_admitted"] is True
    assert selected.info["routing_policy"]["quality_admitted"] is True
    assert selected.client.expected_adapter == "a" * 64
    package["routing_policy"] = relevance_profile.POLICY
    raw = encode(package)
    with pytest.raises(ModelUnavailable, match="RELEASE_INVALID"):
        qwen.QwenScreener.selected(raw, digest(raw))


def configure(
    screener: qwen.QwenScreener,
    monkeypatch: pytest.MonkeyPatch,
    *,
    answer: Any = None,
    tokens: int = 100,
) -> list[str]:
    calls: list[str] = []

    def request(path: str, payload: Any = None) -> dict[str, Any]:
        calls.append(path)
        if path == "/apply-template":
            return {"prompt": "exact rendered prompt"}
        if path == "/tokenize":
            return {"tokens": list(range(tokens))}
        if path == "/v1/models":
            return {"data": [{"id": "qwen"}]}
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            answer if answer is not None else {"matches_policy": True}
                        )
                    },
                    "finish_reason": "stop",
                }
            ]
        }

    monkeypatch.setattr(screener.client, "request", request)

    def fetch(url: str) -> Response:
        html = (
            b'<a href="/about">About</a>'
            if url.endswith("/")
            else b"<p>"
            + b"Independent public scientific publication data and indicators. " * 30
            + b"</p>"
        )
        return Response(200, {"content-type": "text/html"}, html)

    monkeypatch.setattr(site_gateway, "Gateway", lambda: fetch)
    return calls


def test_full_site_binary_answer_is_preserved_without_quality_admission(
    screener: qwen.QwenScreener, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = configure(screener, monkeypatch)
    screener.ready()
    incoming = context()
    outcome, result = screener.classify(incoming)
    assert outcome == "REVIEW"
    assert result["model_response"] == {"matches_policy": True}
    assert result["classification_stage"] == "QWEN3_SITE"
    assert result["collection"]["added_pages"] == 1
    assert result["collection"]["link_selection"]["rule"] == "OBSERVED_CONTENT_LINKS_V1"
    assert result["collection"]["attempts"][1]["discovered_on"] == incoming["url"]
    assert result["documents"][0]["request"]["document"]["text"] == "research " * 30
    assert (
        sum(len(item["request"]["document"]["text"]) for item in result["documents"])
        <= 8000
    )
    assert calls[-3:] == ["/apply-template", "/tokenize", "/v1/chat/completions"]


@pytest.mark.parametrize(
    "answer",
    [
        {"matches_policy": "false"},
        {"matches_policy": False, "confidence": 1},
        {"decision": "REJECT"},
    ],
)
def test_invalid_response_never_becomes_a_thematic_negative(
    screener: qwen.QwenScreener, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    configure(screener, monkeypatch, answer=answer)
    with pytest.raises(ValueError, match="BINARY_ANSWER_INVALID"):
        screener.classify(context())


def test_context_overflow_is_not_silently_truncated(
    screener: qwen.QwenScreener, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = configure(screener, monkeypatch, tokens=4096)
    with pytest.raises(ValueError, match="CONTEXT_EXCEEDED"):
        screener.classify(context())
    assert "/v1/chat/completions" not in calls


def test_old_oversize_base_text_is_not_silently_cut(
    screener: qwen.QwenScreener, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = configure(screener, monkeypatch)
    with pytest.raises(ValueError, match="BASE_TEXT_BUDGET_EXCEEDED"):
        screener.classify(context(body="x" * 4001))
    assert calls == []


def test_blocked_memory_is_not_a_ready_model(screener: qwen.QwenScreener) -> None:
    path = screener.client.root / "status.json"
    status = json.loads(path.read_text())
    status["state"] = "BLOCKED_MEMORY"
    path.write_text(json.dumps(status))
    with pytest.raises(ModelUnavailable, match="HOST_NOT_READY"):
        screener.ready()


def test_stand_provider_uses_confidence_schema_and_routes_accept(
    screener: qwen.QwenScreener, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = dict(screener.release)
    package.update(
        {
            "schema_version": "QWEN3_SITE_V2",
            "admission": "STAND_HEURISTIC",
            "routing_policy": confidence_profile.POLICY,
            "prompt_digest": digest(confidence_profile.SYSTEM.encode()),
        }
    )
    path = tmp_path / "stand.json"
    path.write_bytes(encode(package))
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    stand = qwen.QwenScreener(path, digest(path.read_bytes()))
    configure(stand, monkeypatch, answer={"matches_policy": True, "confidence": 90})
    outcome, result = stand.classify(context())
    assert outcome == "ACCEPT"
    assert result["confidence"] == 90
    assert result["quality_admitted"] is False
    assert (
        result["request"]["response_format"]["json_schema"]["schema"]
        == confidence_profile.SCHEMA
    )
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "production")
    with pytest.raises(ModelUnavailable, match="RELEASE_INVALID"):
        qwen.QwenScreener(path, digest(path.read_bytes()))


@pytest.mark.parametrize(
    ("score", "outcome"),
    [(60, "REVIEW"), (85, "REVIEW"), (86, "ACCEPT"), (100, "ACCEPT")],
)
def test_new_stand_release_uses_positive_relevance(
    screener: qwen.QwenScreener,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    score: int,
    outcome: str,
) -> None:
    package = dict(screener.release)
    package.update(
        schema_version="QWEN3_SITE_V3",
        admission="STAND_HEURISTIC",
        routing_policy=relevance_profile.POLICY,
        prompt_digest=digest(relevance_profile.SYSTEM.encode()),
    )
    path = tmp_path / "relevance.json"
    path.write_bytes(encode(package))
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    stand = qwen.QwenScreener(path, digest(path.read_bytes()))
    configure(
        stand, monkeypatch, answer={"matches_policy": True, "relevance_score": score}
    )
    actual, result = stand.classify(context())
    assert actual == outcome
    assert result["relevance_score"] == score
    assert result["score_kind"] == "MODEL_POSITIVE_RELEVANCE_UNCALIBRATED"
    assert result["confidence"] is None
    assert result["confidence_kind"] is None
    assert result["quality_admitted"] is False
    assert (
        result["request"]["response_format"]["json_schema"]["schema"]
        == relevance_profile.SCHEMA
    )
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "production")
    with pytest.raises(ModelUnavailable, match="RELEASE_INVALID"):
        qwen.QwenScreener(path, digest(path.read_bytes()))


def test_release_generator_selects_new_score_without_changing_review_only() -> None:
    source = json.loads((Path(__file__).parents[1] / "model-lock.json").read_text())
    installed = {
        "owner": "advance-screening",
        "model_digest": source["models"][0]["sha256"],
        "binary_digest": "test-engine",
    }
    package = release(source, installed, stand_heuristic=True)
    assert package["schema_version"] == "QWEN3_SITE_V3"
    assert package["routing_policy"] == relevance_profile.POLICY
    assert package["prompt_digest"] == digest(relevance_profile.SYSTEM.encode())
    assert release(source, installed)["schema_version"] == "QWEN3_SITE_V1"
