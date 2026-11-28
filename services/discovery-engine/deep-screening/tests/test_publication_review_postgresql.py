"""Exact outgoing packet review on the explicitly disposable owner database."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier
from typing import cast
from uuid import uuid4

import pytest
from admission_fixtures import RELEASE
from semantic_fixtures import accepted_event, model_output, publication
from sqlalchemy import text

from deep_screening.contracts import digest, encode
from deep_screening.policy_projection import PolicyProjection
from deep_screening.publication_review import decide, register, snapshot
from deep_screening.storage import Repository


@dataclass(frozen=True)
class Packet:
    review_id: str | None
    job_id: str
    acceptance_id: str
    event_id: str | None
    package_id: str | None
    payload: bytes | None


def complete_packet(
    repository: Repository, *, held: bool = True, decision: str = "SUITABLE"
) -> Packet:
    """Use the ordinary completion transaction, with synthetic model data only."""
    policy = publication()
    assert PolicyProjection(repository.engine).ingest(
        encode(policy), topic="policy.published.v4"
    )
    assert repository.ingest(accepted_event(policy["data"]["policy_ref"]))
    with repository.engine.begin() as connection:
        job = connection.execute(text("SELECT job_id FROM deep_job")).scalar_one()
        request = str(uuid4())
        connection.execute(
            text(
                "INSERT INTO deep_single_step("
                "request_id,job_id,actor,rationale,request_digest,state) "
                "VALUES(:id,:job,'test','Disposable packet review',:digest,'RUNNING')"
            ),
            {"id": request, "job": job, "digest": digest(b"synthetic exact step")},
        )
        review_id = (
            register(connection, request, job, "test", "Inspect outgoing packet")
            if held
            else None
        )
    lease = repository.claim(
        "single-step:" + request,
        target_job_id=job,
        step_id=request,
        require_subject=True,
    )
    assert lease is not None
    result = model_output(
        {"url": lease.target_url, "content_digest": digest(b"synthetic material")}
    )
    result["decision"] = decision
    if decision != "SUITABLE":
        result["candidates"] = []
    repository.complete(
        lease,
        result,
        coverage={},
        model_release_digest=RELEASE,
        instruction_digest=digest(b"synthetic research instruction"),
    )
    with repository.engine.connect() as connection:
        row = connection.execute(
            text("SELECT event_id,payload FROM deep_outbox")
        ).one_or_none()
        package = connection.execute(
            text("SELECT package_id FROM deep_package")
        ).scalar_one_or_none()
    return Packet(
        review_id,
        lease.job_id,
        lease.acceptance_id,
        row.event_id if row is not None else None,
        package,
        bytes(row.payload) if row is not None else None,
    )


def command(
    repository: Repository,
    packet: Packet,
    *,
    action: str = "APPROVE",
    command_id: str | None = None,
    expected_digest: str | None = None,
    rationale: str = "Reviewed this exact synthetic packet",
) -> dict[str, object]:
    assert packet.review_id is not None and packet.payload is not None
    return decide(
        repository.engine,
        packet.review_id,
        action=action,
        expected_payload_digest=expected_digest or digest(packet.payload),
        command_id=command_id or str(uuid4()),
        actor="synthetic-test-operator",
        rationale=rationale,
    )


def test_pending_packet_survives_repository_recreation(repository: Repository) -> None:
    packet = complete_packet(repository)
    assert packet.review_id is not None and packet.payload is not None
    assert snapshot(repository.engine, packet.review_id)["state"] == "PENDING"
    assert repository.next_outbox() is None
    url = repository.engine.url.render_as_string(hide_password=False)
    repository.engine.dispose()
    recreated = Repository(url)
    try:
        recreated.verify_schema()
        assert recreated.next_outbox() is None
        state = snapshot(recreated.engine, packet.review_id)
        assert state["state"] == "PENDING"
        assert state["payload_digest"] == digest(packet.payload)
        with recreated.engine.connect() as connection:
            assert (
                bytes(
                    connection.execute(
                        text("SELECT payload FROM deep_outbox")
                    ).scalar_one()
                )
                == packet.payload
            )
    finally:
        recreated.engine.dispose()


def test_approval_releases_original_bytes_through_ordinary_outbox(
    repository: Repository,
) -> None:
    packet = complete_packet(repository)
    approved = command(repository, packet)
    assert approved["state"] == "APPROVED"
    assert approved["model_decision_modified"] is False
    outgoing = repository.next_outbox()
    assert outgoing is not None
    assert outgoing["event_id"] == packet.event_id
    assert bytes(cast(bytes, outgoing["payload"])) == packet.payload
    repository.mark_published(cast(str, packet.event_id))
    assert repository.next_outbox() is None


def test_rejection_never_publishes_or_relabels_model_result(
    repository: Repository,
) -> None:
    packet = complete_packet(repository)
    with repository.engine.connect() as connection:
        original = connection.execute(
            text("SELECT decision,result FROM deep_job")
        ).one()
    rejected = command(repository, packet, action="REJECT")
    assert rejected["state"] == "REJECTED"
    assert rejected["model_decision_modified"] is False
    assert repository.next_outbox() is None
    with repository.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT decision,result FROM deep_job")).one()
            == original
        )
        assert original.decision == "SUITABLE"
        assert (
            connection.execute(text("SELECT revoked_at FROM deep_package")).scalar_one()
            is not None
        )
        assert (
            bytes(
                connection.execute(text("SELECT payload FROM deep_outbox")).scalar_one()
            )
            == packet.payload
        )
        assert (
            connection.execute(
                text("SELECT published_at FROM deep_outbox")
            ).scalar_one()
            is None
        )
    with pytest.raises(ValueError, match="STATE_CONFLICT"):
        command(repository, packet)


@pytest.mark.parametrize("action", ["APPROVE", "REJECT"])
def test_command_replay_is_exact_and_conflicting_reuse_is_rejected(
    repository: Repository, action: str
) -> None:
    packet = complete_packet(repository)
    identifier = str(uuid4())
    first = command(repository, packet, action=action, command_id=identifier)
    assert command(repository, packet, action=action, command_id=identifier) == first
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        command(
            repository,
            packet,
            action=action,
            command_id=identifier,
            rationale="Different operator intent",
        )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_publication_review_command")
            ).scalar_one()
            == 1
        )


def test_concurrent_replay_persists_one_decision(repository: Repository) -> None:
    packet = complete_packet(repository)
    identifier, barrier = str(uuid4()), Barrier(2)

    def approve() -> dict[str, object]:
        barrier.wait(timeout=5)
        return command(repository, packet, command_id=identifier)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert results[0] == results[1]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_publication_review_command")
            ).scalar_one()
            == 1
        )


def test_wrong_digest_leaves_original_packet_pending(repository: Repository) -> None:
    packet = complete_packet(repository)
    with pytest.raises(ValueError, match="PAYLOAD_CHANGED"):
        command(repository, packet, expected_digest=digest(b"not this packet"))
    assert packet.review_id is not None
    assert snapshot(repository.engine, packet.review_id)["state"] == "PENDING"
    assert repository.next_outbox() is None


@pytest.mark.parametrize("revoke", ["admission", "package"])
def test_revoked_admission_or_package_cannot_be_approved(
    repository: Repository, revoke: str
) -> None:
    packet = complete_packet(repository)
    with repository.engine.begin() as connection:
        statement = (
            "UPDATE deep_acceptance SET active=false,revoked_at=now()"
            if revoke == "admission"
            else "UPDATE deep_package SET revoked_at=now()"
        )
        connection.execute(text(statement))
    with pytest.raises(ValueError, match="ADMISSION_REVOKED"):
        command(repository, packet)
    assert repository.next_outbox() is None


def test_payload_tampering_fails_snapshot_and_decision(repository: Repository) -> None:
    packet = complete_packet(repository)
    with repository.engine.begin() as connection:
        connection.execute(
            text("UPDATE deep_outbox SET payload=:payload"),
            {"payload": encode({"synthetic": "different bytes"})},
        )
    assert packet.review_id is not None
    with pytest.raises(ValueError, match="PAYLOAD_CHANGED"):
        snapshot(repository.engine, packet.review_id)
    with pytest.raises(ValueError, match="PAYLOAD_CHANGED"):
        command(repository, packet)
    assert repository.next_outbox() is None


def test_non_opt_in_packet_keeps_ordinary_outbox_behavior(
    repository: Repository,
) -> None:
    packet = complete_packet(repository, held=False)
    assert packet.review_id is None
    outgoing = repository.next_outbox()
    assert outgoing is not None and outgoing["event_id"] == packet.event_id
    assert bytes(cast(bytes, outgoing["payload"])) == packet.payload
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_publication_review")
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("decision", ["REVIEW", "UNSUITABLE"])
def test_nonpositive_completion_has_no_packet_to_approve(
    repository: Repository, decision: str
) -> None:
    packet = complete_packet(repository, decision=decision)
    assert packet.review_id is not None and packet.payload is None
    assert snapshot(repository.engine, packet.review_id)["state"] == "NOT_REQUIRED"
    assert repository.next_outbox() is None
    with pytest.raises(ValueError, match="STATE_CONFLICT"):
        decide(
            repository.engine,
            packet.review_id,
            action="APPROVE",
            expected_payload_digest=digest(b"nonexistent packet"),
            command_id=str(uuid4()),
            actor="test",
            rationale="Must never create a packet from a review",
        )
