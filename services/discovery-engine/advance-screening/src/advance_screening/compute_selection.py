"""Canonical own container hardware selection, independent of host toolchains."""

from __future__ import annotations

import re
from typing import Any, cast

from .events import object_value


def gpu_identifier(value: Any) -> str:
    """Select a physical GPU UUID, never all, an index or a shell option."""
    if (
        not isinstance(value, str)
        or re.fullmatch(
            r"GPU-[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value
        )
        is None
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_GPU_IDENTIFIER_INVALID")
    return value


def validate(value: Any) -> dict[str, Any]:
    """The CPU path cannot silently claim a GPU or a working LoRA trainer."""
    selected = object_value(value)
    if (
        set(selected) != {"owner", "schema_version", "backend", "devices", "training"}
        or selected["owner"] != "advance-screening"
        or type(selected["schema_version"]) is not int
        or selected["schema_version"] != 1
        or selected["backend"] not in {"cpu", "cuda"}
        or type(selected["training"]) is not bool
        or not isinstance(selected["devices"], list)
        or (
            selected["backend"] == "cpu"
            and (selected["devices"] or selected["training"])
        )
        or (
            selected["backend"] == "cuda"
            and len(cast(list[Any], selected["devices"])) != 1
        )
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_SELECTION_INVALID")
    if selected["devices"]:
        gpu_identifier(selected["devices"][0])
    return selected
