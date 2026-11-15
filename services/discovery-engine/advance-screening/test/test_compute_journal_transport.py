"""A real child crash and HTTP disconnect against disposable owner PostgreSQL."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import text
from test_compute_journal import RELEASE, leased, stored

from advance_screening.compute_journal import BLOCKER
from advance_screening.compute_provider import ProviderClient, ProviderFailure
from advance_screening.events import encode
from advance_screening.queue import Queue
from advance_screening.repository import Repository


@contextmanager
def provider(
    repository: Repository, *, disconnect: bool = False
) -> Generator[tuple[str, list[bytes]]]:
    calls: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(raw)
            with repository.engine.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT state FROM stage_compute_submission")
                    ).scalar_one()
                    == "SENDING"
                )
            if disconnect:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            value = json.loads(raw)
            body = encode(
                {
                    **{
                        k: value[k]
                        for k in (
                            "schema_version",
                            "owner",
                            "task",
                            "request_id",
                            "release_digest",
                        )
                    },
                    "output": {"outcome": "REVIEW"},
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port), calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_crash_after_http_200_cannot_cause_a_second_post(
    repository: Repository,
) -> None:
    _queue, lease, _submission = leased(repository)
    child = """
import json,os
from sqlalchemy import create_engine
from advance_screening.compute_journal import Submission
from advance_screening.compute_provider import ProviderClient
engine=create_engine(os.environ['COMPUTE_TEST_DATABASE_URL'],hide_parameters=True)
lease=json.loads(os.environ['COMPUTE_TEST_LEASE'])
client=ProviderClient(os.environ['COMPUTE_TEST_RELEASE'])
client.submission=Submission(engine,lease['job_id'],lease['generation'],lease['attempt'],lease['worker_id'],os.environ['COMPUTE_TEST_RELEASE'])
original=client._request
def accepted(path,body=None):
 result=original(path,body)
 os._exit(73)
client._request=accepted
client.infer('one:attempt-1',{})
"""
    with provider(repository) as (endpoint, calls):
        env = dict(
            os.environ,
            PYTHONPATH=os.pathsep.join(
                [
                    str(Path(__file__).resolve().parents[1] / "src"),
                    os.environ.get("PYTHONPATH", ""),
                ]
            ),
            AELEV_ASC_COMPUTE_ENDPOINT=endpoint,
            COMPUTE_TEST_DATABASE_URL=repository.engine.url.render_as_string(
                hide_password=False
            ),
            COMPUTE_TEST_LEASE=json.dumps(
                {
                    "job_id": lease.job_id,
                    "generation": lease.generation,
                    "attempt": lease.attempt,
                    "worker_id": lease.worker_id,
                }
            ),
            COMPUTE_TEST_RELEASE=RELEASE,
        )
        result = subprocess.run(
            [sys.executable, "-c", child], env=env, capture_output=True, timeout=20
        )
        assert result.returncode == 73
        assert len(calls) == 1 and bytes(stored(repository)["request_body"]) == calls[0]
        assert stored(repository)["state"] == "SENDING"
        with repository.engine.begin() as connection:
            connection.execute(
                text("UPDATE stage_job SET lease_until=now()-interval '1 second'")
            )
        assert Queue(repository.engine).claim("replacement", RELEASE) is None
        assert Queue(repository.engine).claim("replacement", RELEASE) is None
        assert len(calls) == 1 and stored(repository)["state"] == "UNKNOWN"


def test_peer_accepting_post_then_disconnecting_is_held(
    repository: Repository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue, lease, submission = leased(repository)
    with provider(repository, disconnect=True) as (endpoint, calls):
        monkeypatch.setenv("AELEV_ASC_COMPUTE_ENDPOINT", endpoint)
        client = ProviderClient(RELEASE)
        client.submission = submission
        with pytest.raises(ProviderFailure, match="COMPUTE_UNREACHABLE"):
            client.infer("one:attempt-1", {})
        queue.fail(lease, "ASC_COMPUTE_UNREACHABLE")
        assert Queue(repository.engine).claim("replacement", RELEASE) is None
        with pytest.raises(ValueError, match="WORK_LEASE_LOST|" + BLOCKER):
            client.infer("one:attempt-1", {})
        assert len(calls) == 1 and stored(repository)["state"] == "UNKNOWN"
