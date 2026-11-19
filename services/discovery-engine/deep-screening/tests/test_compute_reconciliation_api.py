"""Real HTTP owner authorization and idempotent reconciliation over PostgreSQL."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from http.client import HTTPConnection
from typing import Any
from urllib.parse import quote

import uvicorn
from sqlalchemy import text
from test_compute_reconciliation import command, held

from deep_screening.api import create_app
from deep_screening.auth import OperatorIdentity
from deep_screening.storage import Repository


class TestAuthenticator:
    def authenticate(self, token: str) -> OperatorIdentity:
        return OperatorIdentity(
            "verified-owner-subject",
            frozenset(
                {"discovery.web.operator"}
                if token == "operator"
                else {"foreign.operator"}
            ),
        )


@contextmanager
def server(owned: Repository) -> Generator[int]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    instance = uvicorn.Server(
        uvicorn.Config(
            create_app(owned, TestAuthenticator()),
            host="127.0.0.1",
            port=0,
            log_config=None,
            access_log=False,
            lifespan="off",
        )
    )
    thread = threading.Thread(
        target=instance.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while (
            not instance.started and thread.is_alive() and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert instance.started, "ASGI HTTP fixture did not start"
        yield listener.getsockname()[1]
    finally:
        instance.should_exit = True
        thread.join(timeout=5)
        listener.close()
        assert not thread.is_alive()


def call(
    port: int,
    method: str,
    path: str,
    *,
    token: str | None = "operator",
    body: dict[str, Any] | None = None,
    key: str | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if key:
        headers["Idempotency-Key"] = key
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(
            method,
            path,
            body=None if body is None else json.dumps(body),
            headers=headers,
        )
        reply = connection.getresponse()
        raw = reply.read()
        return reply.status, json.loads(raw) if raw else {}
    finally:
        connection.close()


def test_journal_routes_require_exact_operator_authority(
    repository: Repository,
) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    route = (
        f"/jobs/{quote(lease.job_id, safe='')}/compute-submissions/"
        f"{detail['submission_id']}"
    )
    with server(repository) as port:
        for path in ["/compute-submissions", route]:
            assert call(port, "GET", path, token=None)[0] == 401
            assert call(port, "GET", path, token="foreign")[0] == 403
        assert (
            call(
                port,
                "POST",
                route + "/reconciliation",
                token=None,
                body=command(detail),
            )[0]
            == 401
        )


def test_real_http_resolution_uses_subject_and_exact_cached_receipt(
    repository: Repository,
) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    route = (
        f"/jobs/{quote(lease.job_id, safe='')}/compute-submissions/"
        f"{detail['submission_id']}"
    )
    with server(repository) as port:
        status, page = call(port, "GET", "/compute-submissions")
        assert status == 200 and page["total"] == 1
        status, actual = call(port, "GET", route)
        assert status == 200
        body, key = command(actual), actual["command_ids"]["RETRY"]
        status, response = call(
            port, "POST", route + "/reconciliation", body=body, key=key
        )
        assert status == 200 and response["actor"] == "verified-owner-subject"
        assert call(port, "POST", route + "/reconciliation", body=body, key=key) == (
            200,
            response,
        )
        assert call(port, "GET", "/compute-submissions")[1]["total"] == 0
        assert call(port, "GET", "/compute-submissions?state=ALL")[1]["total"] == 1
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 1
        )


def test_http_actor_injection_cannot_release_the_hold(repository: Repository) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    route = (
        f"/jobs/{quote(lease.job_id, safe='')}/compute-submissions/"
        f"{detail['submission_id']}/reconciliation"
    )
    with server(repository) as port:
        assert (
            call(port, "POST", route, body={**command(detail), "actor": "spoofed"})[0]
            == 400
        )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM deep_compute_reconciliation")
            ).scalar_one()
            == 0
        )
