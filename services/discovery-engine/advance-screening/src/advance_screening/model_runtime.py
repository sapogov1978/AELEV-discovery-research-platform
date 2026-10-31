"""Selected model boundary; software test doubles never grant admission."""

from pathlib import Path
from typing import Any, Protocol


class ModelUnavailable(RuntimeError):
    pass


class Predictor(Protocol):
    bundle_digest: str
    classifier: Any
    info: dict[str, Any]

    def classify(self, context: dict[str, Any]) -> tuple[str, dict[str, Any]]: ...


class PredictorLoader(Protocol):
    def __call__(self, path: Path, expected_digest: str) -> Predictor: ...
