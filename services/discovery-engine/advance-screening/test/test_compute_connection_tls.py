"""Real loopback mTLS handover with synthetic SVIDs, never real Qwen or SQL."""

from __future__ import annotations

import json
import threading
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_spire_identity as source
from sqlalchemy import text
from test_installation_plan import public_plan
from test_spire_identity import authority as authority_fixture

from advance_screening import installation_training_guard as sql_guard
from advance_screening.compute_runtime import ComputeServer
from advance_screening.events import digest
from advance_screening.installation_client import reserve_root
from advance_screening.installation_compute_connection import apply, selected_release
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import control_descriptor, parameters
from advance_screening.json_codec import encode
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen import ModelClient
from advance_screening.qwen_release import release

REGISTERED_AUTHORITY = authority_fixture


@pytest.mark.parametrize("state", ["BLOCKED_MEMORY", "STARTING"])
@pytest.mark.parametrize(
    "postgres", [False, True], ids=["file-and-tls", "sql-barrier-and-tls"]
)
def test_same_identity_transport_applies_without_ready_or_inference(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    postgres: bool,
) -> None:
    repository = request.getfixturevalue("repository") if postgres else None
    raw_plan = public_plan()
    raw_plan["environment"] = "test"
    raw_plan["kafka"]["protocol"] = "SSL"
    raw_plan["spire"]["trust_domain"] = source.TRUST
    installation = raw_plan["installation_id"]
    monkeypatch.setattr(source, "INSTALLATION", installation)
    authority = request.getfixturevalue("authority_fixture")
    root = reserve_root(tmp_path / "client", "control-client", installation)
    source.material(root / "qwen/svid", "control", authority)
    server_root = tmp_path / "svid-server"
    source.material(server_root, "compute", authority)
    lock = json.loads((Path(__file__).parents[1] / "model-lock.json").read_bytes())
    raw_release = encode(
        release(
            lock,
            {
                "owner": "advance-screening",
                "model_digest": lock["models"][0]["sha256"],
                "binary_digest": "synthetic-engine",
            },
        )
    )
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "status.json").write_bytes(
        encode(
            {
                "owner": "advance-screening",
                "installation_id": installation,
                "model_digest": lock["models"][0]["sha256"],
                "engine_digest": "synthetic-engine",
                "state": state,
                "reason": "HOST_MEMORY_BUDGET_UNAVAILABLE",
                "run_id": str(uuid.uuid4()),
                "supervisor_pid": 17,
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )
    )
    server = ComputeServer(
        ("127.0.0.1", 0),
        root=runtime,
        installation_id=installation,
        backend_port=1,
        credentials=server_root,
        spire_environment="test",
        trust_domain=source.TRUST,
    )
    raw_plan["compute"]["url"] = f"https://localhost:{server.server_port}"
    plan = Plan.model_validate(raw_plan)
    old = {**control_descriptor(parameters(plan)), "url": "https://old.invalid:18190"}
    (root / "qwen/connection.json").write_bytes(encode(old))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        database = tmp_path / "database"
        database.mkdir()
        if repository is not None:
            (database / "url").write_text(
                repository.engine.url.render_as_string(hide_password=False)
            )
            (database / "password").write_text("")

            # This fixture proves actual SQL locking, not production SQL PKI policy.
            def local_connection(_: Path) -> tuple[dict[str, Any], str]:
                return {}, ""

            monkeypatch.setattr(sql_guard, "connection", local_connection)
            from advance_screening import (
                installation_compute_connection as connection_module,
            )

            original_probe = connection_module.probe

            def guarded_probe(*args: Any) -> dict[str, Any]:
                with repository.engine.begin() as active:
                    locked = active.execute(
                        text(
                            "SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"
                        ),
                        {"key": sql_guard.TRAINING_REQUEST_LOCK},
                    ).scalar_one()
                    assert locked is False
                return original_probe(*args)

            monkeypatch.setattr(connection_module, "probe", guarded_probe)
        fallback = (raw_release, digest(raw_release))
        report = apply(
            plan,
            root,
            daemon_id="isolated-engine",
            release_source=(
                (lambda: selected_release(database, fallback))
                if repository is not None
                else lambda: fallback
            ),
            quiescence=(
                sql_guard.training_guard(database)
                if repository is not None
                else nullcontext(lambda: None)
            ),
        )
        assert report["binding_applied"] is True
        assert (
            report["model_ready"]
            is report["inference_requested"]
            is report["queue_resumed"]
            is False
        )
        client = ModelClient(root / "qwen", lock["models"][0]["sha256"])
        assert client.request("/v1/runtime/status")["state"] == state
        with pytest.raises(ModelUnavailable):
            client.host_status("synthetic-engine")
        assert server.server_port == int(plan.compute.url.rsplit(":", 1)[1])
        if repository is not None:
            with repository.engine.connect() as active:
                assert (
                    active.execute(
                        text(
                            "SELECT desired_state FROM process_control "
                            "WHERE role='worker'"
                        )
                    ).scalar_one()
                    == "PAUSED"
                )
                assert (
                    active.execute(
                        text("SELECT count(*) FROM stage_model_selection")
                    ).scalar_one()
                    == 0
                )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
