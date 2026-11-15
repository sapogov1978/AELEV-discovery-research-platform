"""Compute presentation distinguishes absent selection from lost runtime."""

from __future__ import annotations

from typing import Any

from advance_screening.compute_status import provider


class Result:
    def __init__(self, *, rows: list[dict[str, Any]] | None = None, scalar: Any = None):
        self.rows = rows or []
        self.scalar = scalar

    def mappings(self) -> Result:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self.rows

    def scalar_one_or_none(self) -> Any:
        return self.scalar


class Connection:
    def __init__(
        self, selected: str | None, workers: list[dict[str, Any]] | None = None
    ):
        self.selected = selected
        self.workers = workers or []

    def execute(self, statement: object) -> Result:
        query = str(statement)
        if "stage_runtime_status" in query:
            return Result(rows=self.workers)
        if "stage_model_selection" in query:
            return Result(scalar=self.selected)
        raise AssertionError(query)


def test_absent_provider_selection_is_confirmed_missing() -> None:
    value = provider(Connection(None))  # type: ignore[arg-type]

    assert value == {
        "status": "MISSING",
        "blocker": "ASC_COMPUTE_NOT_CONFIGURED",
        "info": None,
    }


def test_selected_provider_without_worker_remains_unknown() -> None:
    value = provider(Connection("sha256:" + "a" * 64))  # type: ignore[arg-type]

    assert value == {
        "status": "UNAVAILABLE",
        "blocker": "ASC_WORKER_UNAVAILABLE",
        "info": None,
    }


def test_legacy_provider_self_admission_is_not_displayed_as_owner_admission() -> None:
    worker = {
        "blocker": None,
        "model_info": {
            "bundle_digest": "sha256:" + "a" * 64,
            "admission_status": "QUALITY_ADMITTED",
            "quality_admitted": True,
        },
    }
    value = provider(Connection(None, [worker]))  # type: ignore[arg-type]
    assert value["status"] == "NOT_ADMITTED"


def test_admitted_workers_require_same_image_and_owner_decision() -> None:
    info = {
        "bundle_digest": "sha256:" + "a" * 64,
        "admission_status": "QUALITY_ADMITTED",
        "quality_admitted": True,
        "image_digest": "sha256:" + "b" * 64,
        "admission_digest": "sha256:" + "c" * 64,
        "admission_id": "owner-decision",
    }
    first = {"blocker": None, "model_info": info}
    value = provider(Connection(None, [first]))  # type: ignore[arg-type]
    assert value["status"] == "ADMITTED"
    for key in ("image_digest", "admission_digest"):
        second = {"blocker": None, "model_info": {**info, key: "sha256:" + "e" * 64}}
        value = provider(Connection(None, [first, second]))  # type: ignore[arg-type]
        assert value["status"] == "BLOCKED"
        assert value["blocker"] == "ASC_COMPUTE_RELEASES_CONFLICT"
