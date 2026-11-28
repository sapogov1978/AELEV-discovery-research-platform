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
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest
from admission_fixtures import configure
from sqlalchemy import text
from test_compute_journal import RELEASE, leased, stored

from deep_screening.compute_journal import BLOCKER
from deep_screening.contracts import encode
from deep_screening.model_connector import ModelConnector, ModelConnectorError
from deep_screening.research import INSTRUCTION_DIGEST
from deep_screening.storage import Repository


@contextmanager
def provider(
    repository: Repository, *, disconnect: bool = False
) -> Generator[tuple[str, list[bytes]]]:
    calls: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            body = encode(
                {
                    "schema_version": 1,
                    "owner": "deep-screening",
                    "task": "SENSOR_SURFACE",
                    "release_digest": RELEASE,
                    "state": "READY",
                    "blocker": None,
                    "capabilities": ["INFERENCE"],
                    "observed_at": datetime.now(UTC).isoformat(),
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(raw)
            with repository.engine.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT state FROM deep_compute_submission")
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
                    "output": {"decision": "REVIEW"},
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    lease, _submission = leased(repository)
    child = r"""
import json,os
from sqlalchemy import create_engine
from deep_screening.compute_journal import Submission
from deep_screening.model_connector import ModelConnector
from deep_screening.research import INSTRUCTION_DIGEST
engine=create_engine(os.environ['COMPUTE_TEST_DATABASE_URL'],hide_parameters=True)
lease=json.loads(os.environ['COMPUTE_TEST_LEASE'])
submission=Submission(engine,lease['job_id'],lease['attempt'],lease['worker_id'],os.environ['COMPUTE_TEST_RELEASE'])
original=ModelConnector._request
def accepted(self,path,body=None):
 result=original(self,path,body)
 if path=='/v1/analyze':os._exit(73)
 return result
ModelConnector._request=accepted
client=ModelConnector(os.environ['AELEV_DSS_MODEL_ENDPOINT'],os.environ['COMPUTE_TEST_RELEASE'],2,30,submission=submission)
client.infer('one:attempt-1',{'instruction_digest':INSTRUCTION_DIGEST})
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
            AELEV_DSS_MODEL_ENDPOINT=endpoint,
            COMPUTE_TEST_DATABASE_URL=repository.engine.url.render_as_string(
                hide_password=False
            ),
            COMPUTE_TEST_LEASE=json.dumps(
                {
                    "job_id": lease.job_id,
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
        assert (
            len(calls) == 1
            and bytes(cast(bytes, stored(repository)["request_body"])) == calls[0]
        )
        assert stored(repository)["state"] == "SENDING"
        with repository.engine.begin() as connection:
            connection.execute(
                text("UPDATE deep_job SET lease_until=now()-interval '1 second'")
            )
        assert repository.claim("replacement") is None
        assert repository.claim("replacement") is None
        assert len(calls) == 1 and stored(repository)["state"] == "UNKNOWN"


def test_peer_accepting_post_then_disconnecting_is_held(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(tmp_path, monkeypatch)
    lease, submission = leased(repository)
    with provider(repository, disconnect=True) as (endpoint, calls):
        client = ModelConnector(endpoint, RELEASE, 2, 30, submission=submission)
        with pytest.raises(ModelConnectorError, match="MODEL_UNREACHABLE"):
            client.infer("one:attempt-1", {"instruction_digest": INSTRUCTION_DIGEST})
        repository.fail(lease, "DSS_MODEL_UNREACHABLE")
        assert repository.claim("replacement") is None
        with pytest.raises(ValueError, match="WORK_LEASE_LOST|" + BLOCKER):
            client.infer("one:attempt-1", {"instruction_digest": INSTRUCTION_DIGEST})
        assert len(calls) == 1 and stored(repository)["state"] == "UNKNOWN"
