"""Worker orchestration over real recursive collection; no SQL or remote calls."""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import cast

import pytest
from research_fixtures import ORIGIN, Source
from semantic_fixtures import model_output, publication
from sqlalchemy import Engine

from deep_screening import worker
from deep_screening.compute_journal import Submission
from deep_screening.contracts import digest, encode
from deep_screening.model_connector import ModelConnector
from deep_screening.research import Document
from deep_screening.research_batches import CachedResource, ResearchCursor
from deep_screening.research_execution import ResearchInterrupted
from deep_screening.research_state import ResearchSession
from deep_screening.storage import Lease, Repository

RELEASE = "sha256:" + "1" * 64
IMAGE = "sha256:" + "2" * 64


def subject_snapshot() -> dict[str, object]:
    data = publication()["data"]
    result = {
        key: data[key]
        for key in (
            "policy_ref",
            "publication_id",
            "title",
            "description",
            "source_language",
            "positive_terms",
            "negative_terms",
        )
    }
    result["snapshot_digest"] = digest(encode(result))
    return result


def no_renewal_thread() -> None:
    assert not any(
        t.name == "deep-research-lease" and t.is_alive() for t in threading.enumerate()
    )


class FakeRepository:
    def __init__(self) -> None:
        self.engine = cast(Engine, object())
        self.control: tuple[str, int] = ("RUNNING", 3)
        self.claimable = True
        self.claims = 0
        self.failed: list[tuple[Lease, str]] = []
        self.completed: list[tuple[Lease, dict[str, object], dict[str, object]]] = []
        self.pending = False
        self.lease = Lease(
            job_id="deep-screening-job:" + "a" * 64,
            acceptance_id="synthetic-acceptance",
            site_id="synthetic-site",
            site_url=ORIGIN,
            target_id="synthetic-target",
            target_url=ORIGIN,
            target_kind="ORIGIN",
            policy_ref=cast(str, subject_snapshot()["policy_ref"]),
            source_job_id="synthetic-advance-job",
            admission_source="ADVANCE_SCREENING",
            source_event_id="synthetic-event",
            source_reference_id="synthetic-ref",
            override_previous_stages=False,
            attempt=1,
            worker_id="worker-test",
            selection_source="MODEL",
            selection_id=None,
            operator_guidance=None,
        )

    def desired_state(self, _role: str) -> tuple[str, int]:
        return self.control

    def claim(self, _worker: str, **_options: object) -> Lease | None:
        self.claims += 1
        return self.lease if self.claimable else None

    def complete(
        self, lease: Lease, result: dict[str, object], **evidence: object
    ) -> None:
        no_renewal_thread()
        assert lease == self.lease
        self.completed.append((lease, result, evidence))
        self.pending = False

    def fail(self, lease: Lease, reason: str) -> None:
        no_renewal_thread()
        self.failed.append((lease, reason))


class FakeState:
    def __init__(self, repository: FakeRepository) -> None:
        self.repository = repository
        self.session: ResearchSession | None = None
        self.resources: dict[tuple[str, str], CachedResource] = {}
        self.staged: list[tuple[int, int, dict[str, object]]] = []
        self.checkpoints: list[int] = []
        self.finished: list[dict[str, object]] = []
        self.suspended: list[str] = []
        self.authority = True
        self.after_stage: Callable[[], None] = lambda: None
        self.after_checkpoint: Callable[[], None] = lambda: None

    def open(
        self, _lease: Lease, context: dict[str, object], cursor: ResearchCursor
    ) -> ResearchSession:
        if self.session is None:
            self.session = ResearchSession(copy.deepcopy(context), cursor)
        return self.session

    def renew_lease(self, lease: Lease) -> bool:
        return self.authority and lease == self.repository.lease

    def load_resource(self, lease: Lease, kind: str, url: str) -> CachedResource | None:
        assert lease == self.repository.lease
        return self.resources.get((kind, url))

    def record_resource(
        self,
        lease: Lease,
        kind: str,
        document: Document,
        fetched_at: str,
        cursor: ResearchCursor,
    ) -> Document:
        assert lease == self.repository.lease
        document = replace(document, snapshot_id=digest(document.body))
        self.resources[kind, document.url] = CachedResource(document, fetched_at)
        self.save_cursor(lease, cursor)
        return document

    def save_cursor(self, lease: Lease, cursor: ResearchCursor) -> None:
        assert self.session is not None and lease == self.repository.lease
        self.session = ResearchSession(self.session.context, cursor)

    def stage_batch(
        self, lease: Lease, cursor: ResearchCursor, task_input: dict[str, object]
    ) -> int:
        assert lease == self.repository.lease
        self.staged.append((cursor.batch_ordinal, lease.attempt, task_input))
        self.after_stage()
        return cursor.batch_ordinal

    def checkpoint_nonfinal(
        self,
        lease: Lease,
        *,
        batch_ordinal: int,
        task_input: dict[str, object],
        response: dict[str, object],
        result: dict[str, object],
    ) -> Lease:
        assert self.session is not None and lease == self.repository.lease
        assert self.repository.pending and result["decision"] != "SUITABLE"
        assert self.staged[-1] == (batch_ordinal, lease.attempt, task_input)
        assert response["output"] is not None
        self.checkpoints.append(batch_ordinal)
        self.repository.lease = replace(lease, attempt=lease.attempt + 1)
        self.session = ResearchSession(
            self.session.context, self.session.cursor.after_batch()
        )
        self.repository.pending = False
        self.after_checkpoint()
        return self.repository.lease

    def finish_exhausted_review(self, lease: Lease, **evidence: object) -> None:
        no_renewal_thread()
        assert lease == self.repository.lease
        self.finished.append(evidence)
        self.repository.pending = False

    def suspend(self, lease: Lease, reason: str) -> None:
        no_renewal_thread()
        assert lease == self.repository.lease and not self.repository.pending
        self.suspended.append(reason)


class Harness:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, decisions: tuple[str, ...]
    ) -> None:
        self.repository = FakeRepository()
        self.state = FakeState(self.repository)
        self.decisions = decisions
        self.sent: list[dict[str, object]] = []
        self.status: dict[str, object] = {
            "state": "READY",
            "release_digest": RELEASE,
            "image_digest": IMAGE,
            "admission_id": "fixture-admission",
            "admission_digest": "sha256:" + "3" * 64,
        }
        self.output: Callable[[dict[str, object], int], dict[str, object]] | None = None
        self.raise_after_commit = False
        self.progress_count = 0
        self.feedback_calls = 0
        self.connector = ModelConnector("https://provider.test", RELEASE, 2, 30)
        subject = subject_snapshot()

        class Projection:
            def __init__(self, _engine: Engine) -> None:
                pass

            def resolve(self, _policy: str) -> dict[str, object]:
                return subject

        def select_feedback(*_args: object) -> None:
            self.feedback_calls += 1
            return None

        def before_send(_submission: Submission, body: bytes) -> None:
            envelope = cast(dict[str, object], json.loads(body))
            assert self.state.staged[-1][2] == envelope["input"]
            self.sent.append(cast(dict[str, object], envelope["input"]))
            self.repository.pending = True

        def infer(
            connector: ModelConnector, request_id: str, task_input: dict[str, object]
        ) -> dict[str, object]:
            assert connector.submission is not None
            envelope: dict[str, object] = {
                "schema_version": 1,
                "owner": "deep-screening",
                "task": "SENSOR_SURFACE",
                "request_id": request_id,
                "release_digest": RELEASE,
                "input": task_input,
            }
            connector.submission.before_send(encode(envelope))
            if self.raise_after_commit:
                raise ResearchInterrupted("DSS_RESEARCH_CONTROL_CHANGED")
            index = len(self.sent) - 1
            output: dict[str, object]
            if self.output is not None:
                output = self.output(task_input, index)
            elif self.decisions[index] == "SUITABLE":
                documents = cast(list[dict[str, object]], task_input["documents"])
                output = model_output(documents[0])
            else:
                output = {
                    "decision": self.decisions[index],
                    "candidates": [],
                    "unknown_scope": "The supplied subset has no qualifying evidence.",
                }
            return {
                key: value
                for key, value in {**envelope, "output": output}.items()
                if key != "input"
            }

        def progressed() -> None:
            self.progress_count += 1

        def state_factory(_engine: Engine) -> FakeState:
            return self.state

        def provider_status(_connector: ModelConnector) -> dict[str, object]:
            return dict(self.status)

        monkeypatch.setattr(worker, "ResearchState", state_factory)
        monkeypatch.setattr(worker, "PolicyProjection", Projection)
        monkeypatch.setattr(worker, "select_feedback", select_feedback)
        monkeypatch.setattr(worker, "progress", progressed)
        monkeypatch.setattr(ModelConnector, "status", provider_status)
        monkeypatch.setattr(ModelConnector, "infer", infer)
        monkeypatch.setattr(Submission, "before_send", before_send)

    def run(self, source: Source, *, step_id: str | None = None) -> bool:
        return worker.run_once(
            cast(Repository, self.repository),
            self.connector,
            source,
            "worker-test",
            step_id=step_id,
        )


def chain(pages: int) -> Source:
    urls = (ORIGIN, *(ORIGIN + f"page-{index}" for index in range(1, pages)))
    responses: dict[str, tuple[int, dict[str, str], bytes]] = {}
    for index, url in enumerate(urls):
        body = (
            f'<a href="{urls[index + 1]}">Observed next page</a>'.encode()
            if index + 1 < len(urls)
            else b"<p>Observed source material</p>"
        )
        responses[url] = 200, {"content-type": "text/html"}, body
    return Source(responses)


def test_review_continues_to_a_genuine_current_batch_positive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW", "SUITABLE"))
    assert harness.run(chain(19))
    assert len(harness.sent) == 2 and harness.state.checkpoints == [1]
    assert len(harness.repository.completed) == 1
    lease, result, evidence = harness.repository.completed[0]
    assert lease.attempt == 2 and evidence["research_batch_ordinal"] == 2
    execution = cast(dict[str, object], evidence["execution_evidence"])
    assert execution["task_input"] == harness.sent[1]
    assert execution["task_response"] is not None
    assert result["decision"] == "SUITABLE"
    assert cast(dict[str, object], evidence["coverage"])["maximum_depth_reached"] == 16
    assert not cast(dict[str, object], evidence["coverage"])["budget_exhausted"]
    assert "Unvisited observed frontier: 1 URLs" in str(evidence["coverage"])
    assert harness.feedback_calls == 1 and harness.progress_count > 2
    assert not harness.repository.failed and not harness.state.finished


def test_first_qualified_result_stops_further_model_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("SUITABLE",))
    assert harness.run(chain(30))
    assert len(harness.sent) == 1
    assert not harness.state.checkpoints
    assert len(harness.repository.completed) == 1


def test_final_coverage_preserves_earlier_projection_and_robots_omissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW", "SUITABLE"))
    source = chain(19)
    initial = source.responses[ORIGIN]
    source.responses[ORIGIN] = (
        200,
        initial[1],
        b"<p>" + b"x" * 17_000 + b'</p><a href="/private">Unavailable</a>' + initial[2],
    )
    source.responses[ORIGIN + "robots.txt"] = (
        200,
        {"content-type": "text/plain"},
        b"User-agent: *\nDisallow: /private\n",
    )
    assert harness.run(source)
    assert len(harness.repository.completed) == 1
    coverage = cast(dict[str, object], harness.repository.completed[0][2]["coverage"])
    assert coverage["budget_exhausted"] is True
    assert "PROJECTION_LIMITED" in str(coverage["unknown_scope"])
    assert "ROBOTS_DISALLOWED" in str(coverage["unknown_scope"])
    final_collection = cast(dict[str, object], harness.sent[-1]["collection"])
    local_omissions = cast(list[dict[str, str]], final_collection["omissions"])
    assert not {"PROJECTION_LIMITED", "ROBOTS_DISALLOWED"} & {
        item["reason"] for item in local_omissions
    }


def test_last_subset_unsuitable_is_owner_exhaustion_not_a_site_model_relabel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW", "UNSUITABLE"))
    assert harness.run(chain(10))
    assert not harness.repository.completed and not harness.repository.failed
    assert len(harness.state.finished) == 1
    assert (
        cast(dict[str, object], harness.state.finished[0]["result"])["decision"]
        == "UNSUITABLE"
    )
    assert harness.state.finished[0]["batch_ordinal"] == 2


def test_no_usable_material_is_owner_exhaustion_without_infer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ())
    assert harness.run(
        Source({ORIGIN: (404, {"content-type": "text/plain"}, b"Not found")})
    )
    assert not harness.sent and not harness.state.staged
    assert len(harness.state.finished) == 1
    assert set(harness.state.finished[0]) == {"coverage"}
    assert not harness.repository.completed and not harness.repository.failed


def test_control_change_stops_before_another_external_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ())

    class ChangedControl(Source):
        def fetch(
            self, url: str, maximum: int = 524_288
        ) -> tuple[int, dict[str, str], bytes]:
            returned = super().fetch(url, maximum)
            if url == ORIGIN:
                harness.repository.control = ("PAUSED", 4)
            return returned

    source = ChangedControl(chain(3).responses)
    assert harness.run(source)
    assert [url for url, _ in source.calls] == [ORIGIN + "robots.txt", ORIGIN]
    assert harness.state.suspended == ["DSS_RESEARCH_CONTROL_CHANGED"]
    assert not harness.sent and not harness.repository.failed


def test_control_change_after_staging_stops_before_committed_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ())
    harness.state.after_stage = lambda: setattr(
        harness.repository, "control", ("PAUSED", 4)
    )
    assert harness.run(chain(1))
    assert len(harness.state.staged) == 1
    assert not harness.sent and not harness.repository.failed
    assert harness.state.suspended == ["DSS_RESEARCH_CONTROL_CHANGED"]


def test_provider_image_change_between_batches_suspends_without_second_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW",))
    harness.state.after_checkpoint = lambda: harness.status.update(
        {"image_digest": "sha256:" + "f" * 64}
    )
    assert harness.run(chain(12))
    assert len(harness.sent) == 1 and harness.state.checkpoints == [1]
    assert harness.state.suspended == ["DSS_RESEARCH_PROVIDER_CONTEXT_CHANGED"]
    assert not harness.repository.failed


def test_authority_loss_after_staging_prevents_a_paid_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ())
    harness.state.after_stage = lambda: setattr(harness.state, "authority", False)
    assert harness.run(chain(1))
    assert harness.state.suspended == ["DSS_RESEARCH_AUTHORITY_LOST"]
    assert not harness.sent and not harness.repository.failed


def test_past_batch_proof_cannot_be_used_by_a_new_batch_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW", "SUITABLE"))

    def output(_task: dict[str, object], index: int) -> dict[str, object]:
        if index == 0:
            return {
                "decision": "REVIEW",
                "candidates": [],
                "unknown_scope": "Incomplete.",
            }
        previous = cast(list[dict[str, object]], harness.sent[0]["documents"])[0]
        return model_output(previous)

    harness.output = output
    assert harness.run(chain(12))
    assert not harness.repository.completed and not harness.state.finished
    assert len(harness.repository.failed) == 1
    assert "NOT_COLLECTED" in harness.repository.failed[0][1]


def test_interrupt_after_dispatch_never_suspends_a_pending_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch, ("REVIEW",))
    harness.raise_after_commit = True
    assert harness.run(chain(1))
    assert len(harness.sent) == 1 and harness.repository.pending
    assert not harness.state.suspended
    assert len(harness.repository.failed) == 1


@pytest.mark.parametrize("control,step", [("PAUSED", None), ("RUNNING", "exact-step")])
def test_initial_control_must_match_ordinary_or_exact_step(
    monkeypatch: pytest.MonkeyPatch, control: str, step: str | None
) -> None:
    harness = Harness(monkeypatch, ())
    harness.repository.control = control, 3
    source = chain(1)
    assert not harness.run(source, step_id=step)
    assert not source.calls and not harness.repository.claims


def test_no_claim_does_not_research_or_infer(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(monkeypatch, ())
    harness.repository.claimable = False
    source = chain(1)
    assert not harness.run(source)
    assert not source.calls and not harness.sent and harness.state.session is None
