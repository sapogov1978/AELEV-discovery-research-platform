from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from aelev_contracts import validation as contract_validation


@pytest.fixture(autouse=True)
def service_contract_artifact(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    contract_validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        contract_validation,
        "CONTRACT_ROOT",
        Path(__file__).resolve().parents[1] / "contracts",
    )
    yield
    contract_validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]
