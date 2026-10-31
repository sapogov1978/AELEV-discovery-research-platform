"""Read Base Screening settings from its owner-scoped environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import overload

PREFIX = "AELEV_BSS_"


@overload
def environment_value(
    environment: Mapping[str, str], name: str, default: str
) -> str: ...


@overload
def environment_value(
    environment: Mapping[str, str], name: str, default: None = None
) -> str | None: ...


def environment_value(
    environment: Mapping[str, str], name: str, default: str | None = None
) -> str | None:
    """Return one exact setting without legacy aliases or hidden fallbacks."""
    if not name.startswith(PREFIX):
        raise ValueError(f"Base Screening setting must start with {PREFIX}")
    return environment.get(name, default)


@overload
def getenv(name: str, default: str) -> str: ...


@overload
def getenv(name: str, default: None = None) -> str | None: ...


def getenv(name: str, default: str | None = None) -> str | None:
    return environment_value(os.environ, name, default)


def require_environment(name: str) -> str:
    """Preserve the former direct-environ failure without revealing its value."""
    value = getenv(name)
    if value is None:
        raise KeyError(name)
    return value


def require_setting(name: str) -> str:
    """Read one direct or file-backed owner setting without exposing its value."""
    value = getenv(name, "").strip()
    file_name = getenv(f"{name}_FILE", "").strip()
    if value and file_name:
        raise RuntimeError(f"set only one of {name} and {name}_FILE")
    if file_name:
        try:
            value = Path(file_name).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise RuntimeError(f"cannot read {name}_FILE") from error
    if not value:
        raise RuntimeError(f"{name} or {name}_FILE is required")
    return value
