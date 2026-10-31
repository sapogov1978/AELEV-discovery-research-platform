# pyright: reportPrivateUsage=false
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from aelev_runtime.process_control import ProcessInterrupted

from zone_ingestion.catalog import CzdsAvailableZone, CzdsClient
from zone_ingestion.domain import _merge_chunks
from zone_ingestion.repository import ZoneRepository
from zone_ingestion.service import ArtifactStore, ZoneIngestionService
from zone_ingestion.zone_worker import execute_zone_job


def _job(zone: str) -> dict[str, Any]:
    return {
        "request_id": zone,
        "zone_name": zone,
        "request_kind": "ACQUIRE",
        "lease_generation": 7,
        "attempt_count": 1,
    }


def test_process_pause_returns_owned_zone_job_to_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = Mock()
    repository.acquisition_url.return_value = "https://example/com"
    repository.active_granted_zones.return_value = {"com"}
    repository.enabled_delegated_zones.return_value = {"com"}
    repository.processes.checkpoint.side_effect = [
        None,
        ProcessInterrupted("OPERATOR_PROCESS_PAUSED"),
    ]
    clock = iter((0.0, 0.0, 2.0))
    monkeypatch.setattr(
        "zone_ingestion.zone_worker.time.monotonic", lambda: next(clock)
    )
    service, client = Mock(), Mock()
    client.resolve_links.return_value = [Mock()]
    execute_zone_job(
        cast(ZoneRepository, repository),
        cast(ZoneIngestionService, service),
        cast(CzdsClient, client),
        _job("com"),
        worker_id="one",
    )
    service.acquire.assert_not_called()
    repository.finish_acquisition_request.assert_not_called()
    assert repository.retry_acquisition_request.call_args.kwargs["generation"] == 7
    assert (
        repository.retry_acquisition_request.call_args.kwargs["result_code"]
        == "OPERATOR_PROCESS_PAUSED"
    )


def test_orphan_cleanup_is_scoped_to_the_owned_revision(tmp_path: Path) -> None:
    service = ZoneIngestionService(
        cast(ZoneRepository, Mock()), cast(ArtifactStore, Mock()), work_root=tmp_path
    )
    owned = tmp_path / "zone-diff-owned-revision-abandoned"
    other = tmp_path / "zone-diff-other-revision-active"
    canonical = tmp_path / "normalized" / "owned-revision.tsv"
    owned.mkdir()
    other.mkdir()
    canonical.parent.mkdir()
    canonical.write_bytes(b"canonical")
    service._cleanup_revision_temporary_directories("owned-revision")
    assert not owned.exists()
    assert other.is_dir()
    assert canonical.read_bytes() == b"canonical"


def test_failed_zone_does_not_delay_another_zone() -> None:
    repository = Mock()

    def url(zone: str) -> str:
        return f"https://example/{zone}"

    repository.acquisition_url.side_effect = url
    repository.active_granted_zones.return_value = {"com", "research"}
    repository.enabled_delegated_zones.return_value = {"com", "research"}
    repository.provider_revision_state.return_value = None
    entered = threading.Event()
    release = threading.Event()

    def acquire(_client: object, link: object, **_kwargs: object) -> object:
        if link.zone_name == "com":  # type: ignore[attr-defined]
            entered.set()
            assert release.wait(2)
            raise OSError("incomplete")
        assert entered.wait(1)
        return SimpleNamespace(revision_id="research-revision", state="OUTBOX_READY")

    service = Mock()
    service.acquire.side_effect = acquire
    client = Mock()

    def links(
        catalogue: tuple[CzdsAvailableZone, ...], _allowed: set[str]
    ) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                zone_name=catalogue[0].zone_name,
                provider_revision=f"etag:{catalogue[0].zone_name}",
            )
        ]

    client.resolve_links.side_effect = links
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(
            execute_zone_job,
            cast(ZoneRepository, repository),
            cast(ZoneIngestionService, service),
            cast(CzdsClient, client),
            _job("com"),
            worker_id="one",
        )
        fast = pool.submit(
            execute_zone_job,
            cast(ZoneRepository, repository),
            cast(ZoneIngestionService, service),
            cast(CzdsClient, client),
            _job("research"),
            worker_id="two",
        )
        try:
            fast.result(timeout=1)
            assert not slow.done()
            assert (
                repository.finish_acquisition_request.call_args.kwargs["generation"]
                == 7
            )
        finally:
            release.set()
        slow.result(timeout=1)
    assert repository.retry_acquisition_request.call_args.args == ("com",)


def test_unchanged_outbox_ready_revision_waits_without_reprocessing() -> None:
    repository = Mock()
    repository.acquisition_url.return_value = "https://example/gov"
    repository.active_granted_zones.return_value = {"gov"}
    repository.enabled_delegated_zones.return_value = {"gov"}
    repository.provider_revision_state.return_value = "OUTBOX_READY"
    repository.processes.checkpoint.return_value = None
    client = Mock()
    link = SimpleNamespace(provider_revision='etag:"same"')
    client.resolve_links.return_value = [link]
    service = Mock()

    execute_zone_job(
        cast(ZoneRepository, repository),
        cast(ZoneIngestionService, service),
        cast(CzdsClient, client),
        _job("gov"),
        worker_id="one",
    )

    service.acquire.assert_not_called()
    repository.finish_acquisition_request.assert_not_called()
    assert (
        repository.retry_acquisition_request.call_args.kwargs["result_code"]
        == "NO_NEW_PROVIDER_REVISION"
    )


def test_checkpoint_throttles_sql_but_forces_commit_check(tmp_path: Path) -> None:
    repository = Mock()
    repository.checkpoint_run_control.return_value = "RUNNING"
    service = ZoneIngestionService(
        cast(ZoneRepository, repository),
        cast(ArtifactStore, Mock()),
        work_root=tmp_path,
    )
    for _ in range(1000):
        service._checkpoint("revision", "DOWNLOADING")
    assert repository.checkpoint_run_control.call_count == 1
    service._checkpoint("revision", "DOWNLOADING", force=True)
    assert repository.checkpoint_run_control.call_count == 2
    service._checkpoint("revision", "NORMALIZING")
    assert repository.checkpoint_run_control.call_count == 3


def test_multi_pass_merge_is_exact_and_bounded(tmp_path: Path) -> None:
    paths: list[Path] = []
    for index in range(1100):
        path = tmp_path / f"{index}.tsv"
        path.write_text(f"{index:05d}\tvalue\n", encoding="ascii")
        paths.append(path)
    assert list(_merge_chunks(paths)) == [
        f"{index:05d}\tvalue\n" for index in range(1100)
    ]
    assert not list(tmp_path.glob("zone-merge-*"))


def test_open_failure_closes_previous_streams(tmp_path: Path) -> None:
    existing = tmp_path / "existing.tsv"
    existing.write_text("a\tb\n", encoding="ascii")
    with pytest.raises(FileNotFoundError):
        list(_merge_chunks([existing, tmp_path / "missing.tsv"]))
    assert not list(tmp_path.glob("zone-merge-*"))
