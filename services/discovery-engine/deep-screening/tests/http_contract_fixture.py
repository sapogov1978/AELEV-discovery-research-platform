"""Deterministic HTTP-only fixtures; no real policy, research or provider call."""

from __future__ import annotations

from typing import Any

from deep_screening.auth import OperatorIdentity


class FixtureAuthenticator:
    def authenticate(self, token: str) -> OperatorIdentity:
        if token not in {"valid", "no-role"}:
            raise ValueError("invalid fixture token")
        return OperatorIdentity(
            "signed-actor",
            frozenset({"discovery.web.operator"}) if token == "valid" else frozenset(),
        )


class FixtureRepository:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.engine = object()
        self.healthy = True

    def verify_schema(self) -> None:
        if not self.healthy:
            raise RuntimeError("private SQL fixture failure")

    def snapshot(self) -> dict[str, Any]:
        return {
            "worker_state": "PAUSED",
            "worker_revision": 2,
            "items": [],
            "scope_mode": "INTERNET",
            "scope_revision": 1,
            "queue_depth": 3,
            "received": 4,
            "user_list_domains": 0,
            "active": 0,
            "review": 1,
            "enrichment_pending": 0,
            "technical_failures": 0,
            "suitable": 1,
            "unsuitable": 0,
            "sections": 0,
            "pages": 0,
            "packages": 0,
            "locations": 0,
            "completed_hour": 0,
            "completed_day": 0,
        }

    def command(self, *args: object) -> dict[str, object]:
        self.calls.append({"args": args})
        if args[2] == -1:
            raise ValueError("DSS_PROCESS_REVISION_CONFLICT")
        return {"action": args[1], "actor": args[3], "revision": 3}

    def operator_decide(
        self, job_id: str, command: dict[str, object], **kwargs: object
    ) -> dict[str, object]:
        self.calls.append({"job_id": job_id, "command": command, **kwargs})
        if command.get("raise"):
            raise ValueError(str(command["raise"]))
        return {
            "job_id": job_id,
            "actor": kwargs["actor_id"],
            "command_id": kwargs["idempotency_key"],
        }


class FixtureReconciliation:
    def __init__(self, _engine: object) -> None:
        pass

    def queue(self, **kwargs: object) -> dict[str, object]:
        return {"items": [], **kwargs}

    def list(self, job: str, **kwargs: object) -> dict[str, object]:
        return {"job_id": job, "items": [], **kwargs}

    def details(self, job: str, submission: str) -> dict[str, object]:
        if submission == "missing":
            raise KeyError(submission)
        return {"job_id": job, "submission_id": submission}

    def command(
        self, job: str, submission: str, command: dict[str, object], **kwargs: object
    ) -> dict[str, object]:
        return {
            "job_id": job,
            "submission_id": submission,
            "request": command,
            **kwargs,
        }
