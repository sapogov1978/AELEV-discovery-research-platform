"""Compatibility imports for the original MLX optimizer capsule interface."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from advance_screening.optimizer_input import (  # noqa: E402, F401
    MAX_REQUEST_BYTES,
    read_request,
    tokenize_target,
)
from advance_screening.training_protocol import PROFILE  # noqa: E402, F401
