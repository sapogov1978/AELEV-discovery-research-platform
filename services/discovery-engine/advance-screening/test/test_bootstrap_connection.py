"""The initial source connects only after claim, without another operator step."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from test_installation_bootstrap_channel import fixture as fixture
from test_installation_bootstrap_channel import receive

from advance_screening import installation_bootstrap_https as https

REGISTERED_CHANNEL = fixture


class ImmediatePool:
    """Deterministic scheduling; the real threaded listener is tested separately."""

    def __init__(self, **_: Any) -> None:
        pass

    def __enter__(self) -> ImmediatePool:
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def submit(self, action: Any) -> Future[Any]:
        future: Future[Any] = Future()
        try:
            future.set_result(action())
        except Exception as error:
            future.set_exception(error)
        return future


def polling(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Mock, list[float]]:
    clock = [time.time()]
    server = Mock(spec=https.Server, exchange=fixture["exchange"])
    server.handle_request.side_effect = lambda: clock.__setitem__(0, clock[0] + 100)
    monkeypatch.setattr(
        https,
        "time",
        SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]),
    )
    monkeypatch.setattr(https, "ThreadPoolExecutor", ImmediatePool)
    return server, clock


def test_no_claim_never_connects(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _ = polling(fixture, monkeypatch)
    connect = Mock()
    with pytest.raises(ValueError, match="CONNECTION_UNCONFIRMED"):
        https.serve(server, connect)
    connect.assert_not_called()
    assert not fixture["calls"]


def test_claim_connects_once_and_keeps_serving_delivery_retries(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _ = polling(fixture, monkeypatch)
    result = {"binding_applied": True, "model_ready": False}
    connect = Mock(return_value=result)
    handle = server.handle_request.side_effect
    assert callable(handle)

    def request() -> None:
        if not fixture["calls"]:
            receive(fixture)
        handle()

    server.handle_request.side_effect = request
    assert https.serve(server, connect) == result
    connect.assert_called_once_with()
    assert fixture["calls"] == [True]
    assert server.handle_request.call_count > 2


@pytest.mark.parametrize("completed", [False, True])
def test_revoked_invitation_never_starts_connector(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, completed: bool
) -> None:
    server, _ = polling(fixture, monkeypatch)
    if completed:
        receive(fixture)
    fixture["exchange"].revoke()
    connect = Mock()
    with pytest.raises(ValueError, match="CONNECTION_UNCONFIRMED"):
        https.serve(server, connect)
    connect.assert_not_called()


def test_expired_completed_delivery_never_starts_connector(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, clock = polling(fixture, monkeypatch)
    receive(fixture)
    clock[0] = fixture["exchange"].invitation()["expires_at"]
    connect = Mock()
    with pytest.raises(ValueError, match="CONNECTION_UNCONFIRMED"):
        https.serve(server, connect)
    connect.assert_not_called()


def test_submission_is_ordered_with_channel_revocation(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _ = polling(fixture, monkeypatch)
    receive(fixture)
    original = fixture["exchange"].locked
    held = False

    @contextmanager
    def tracked() -> Any:
        nonlocal held
        with original():
            held = True
            try:
                yield
            finally:
                held = False

    monkeypatch.setattr(fixture["exchange"], "locked", tracked)

    def connect() -> dict[str, Any]:
        # ImmediatePool executes the submission synchronously, proving it is
        # inside the lock; the real pool runs the action on its own thread.
        assert held
        return {"binding_applied": True, "model_ready": False}

    assert https.serve(server, connect)["binding_applied"]


@pytest.mark.parametrize("code", sorted(https.CONNECTION_RETRY_CODES))
def test_known_unready_endpoint_retried_until_available(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    server, clock = polling(fixture, monkeypatch)
    receive(fixture)
    observed: list[float] = []

    def connect() -> dict[str, Any]:
        observed.append(clock[0])
        if len(observed) < 3:
            raise ValueError(code)
        return {"binding_applied": True, "model_ready": False}

    assert https.serve(server, connect)["binding_applied"]
    assert len(observed) == 3
    assert observed[1] - observed[0] >= 2
    assert observed[2] - observed[1] >= 5
    assert fixture["calls"] == [True]


@pytest.mark.parametrize(
    "code",
    [
        "ASC_INSTALL_COMPUTE_REMOTE_TLS_REJECTED",
        "ASC_INSTALL_COMPUTE_CONNECTION_RELEASE_CHANGED",
        "ASC_INSTALL_COMPUTE_CONNECTION_CONSUMER_INCOMPATIBLE",
        "ASC_INSTALL_COMPUTE_RUNTIME_UNAVAILABLE",
        "ASC_INSTALL_OPERATION_UNCONFIRMED",
    ],
)
def test_security_drift_and_ambiguous_failures_not_retried(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    server, _ = polling(fixture, monkeypatch)
    receive(fixture)
    connect = Mock(side_effect=ValueError(code))
    with pytest.raises(ValueError, match=code):
        https.serve(server, connect)
    connect.assert_called_once_with()


def test_expiry_while_endpoint_waits_does_not_renew_bootstrap(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _ = polling(fixture, monkeypatch)
    receive(fixture)
    connect = Mock(side_effect=ValueError("ASC_INSTALL_COMPUTE_CONNECTION_REFUSED"))
    with pytest.raises(ValueError, match="CONNECTION_REFUSED"):
        https.serve(server, connect)
    assert connect.call_count > 1
    assert fixture["calls"] == [True]


def test_real_https_retry_is_served_while_connector_waits(
    fixture: dict[str, Any],
) -> None:
    exchange = fixture["exchange"]
    root = fixture["root"]
    entered, release = threading.Event(), threading.Event()

    def connect() -> dict[str, Any]:
        entered.set()
        if not release.wait(10):
            raise ValueError("ASC_TEST_CONNECT_TIMEOUT")
        return {"binding_applied": True, "model_ready": False}

    with https.Server(
        ("127.0.0.1", 0),
        exchange,
        fixture["provider"],
        root / "listener/server.crt",
        root / "listener/server.key",
    ) as server:
        invitation = {
            **exchange.invitation(),
            "url": f"https://localhost:{server.server_port}",
        }
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(https.serve, server, connect)
            try:
                first = https.fetch(
                    invitation, fixture["plan"].installation_id, fixture["request"]
                )
                assert entered.wait(3)
                assert not pending.done()
                assert (
                    https.fetch(
                        invitation, fixture["plan"].installation_id, fixture["request"]
                    )
                    == first
                )
                assert fixture["calls"] == [True, False]
            finally:
                release.set()
                exchange.revoke()
            assert pending.result(timeout=5)["binding_applied"]


def test_source_serve_uses_original_control_scope_and_private_receipt(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys

    from advance_screening import installation_bootstrap_source as sources
    from advance_screening import installation_compute_connect_operator as connector
    from advance_screening import installation_docker
    from advance_screening.installation_files import atomic

    root: Path = fixture["root"]
    config = {
        "plan": fixture["plan"].public(),
        "daemon_id": "isolated",
        "url": "https://localhost:18443",
        "trust_file": str(root / "issuer/ca.crt"),
        "certificate_file": str(root / "listener/server.crt"),
        "key_file": str(root / "listener/server.key"),
        "listen": "127.0.0.1",
        "port": 18443,
        "lifetime": 3600,
    }
    path = root / "source.json"
    atomic(path, json.dumps(config).encode())
    source = Mock(request=fixture["request"])
    monkeypatch.setattr(sources, "Source", Mock(return_value=source))
    docker = Mock()
    monkeypatch.setattr(installation_docker, "Docker", Mock(return_value=docker))
    result = {"binding_applied": True, "model_ready": False}
    connect = Mock(return_value=result)
    monkeypatch.setattr(connector, "run", connect)
    monkeypatch.setattr(https, "Server", MagicMock())

    def serve(_: object, action: Callable[[], object]) -> None:
        action()

    monkeypatch.setattr(https, "serve", serve)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bootstrap",
            "serve",
            "--configuration",
            str(path),
            "--root",
            str(root / "operator"),
        ],
    )
    https.main()
    station = json.loads((root / "operator/channel/compute-request.json").read_bytes())
    request, actual_docker, daemon, connector_root = connect.call_args.args
    assert actual_docker is docker and daemon == "isolated"
    assert request == {
        "owner": "advance-screening",
        "schema_version": 1,
        "action": "compute-connect",
        "plan": config["plan"],
        "operation_id": station["bootstrap_channel"]["claim_id"],
    }
    assert connector_root == root / "operator/connection"
    receipt = root / "operator/channel/connection-result.json"
    assert json.loads(receipt.read_bytes()) == result
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert station["bootstrap_channel"]["code"] not in capsys.readouterr().out
    source.assert_not_called()
