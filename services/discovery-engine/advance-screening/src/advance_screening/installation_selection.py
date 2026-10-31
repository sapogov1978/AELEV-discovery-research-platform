"""Resolve this phase's approved image references once, then render immutable IDs."""

from __future__ import annotations

import re
from typing import Any

from .installation_docker import Docker
from .installation_plan import Plan

ROLES = ("runtime", "ui", "sender", "installer")


def references(plan: Plan, selected: dict[str, str]) -> dict[str, str]:
    """One reference cannot resolve to two releases inside the same operation."""
    if set(selected) != set(ROLES):
        raise ValueError("ASC_INSTALL_IMAGE_SELECTION_INVALID")
    values: dict[str, str] = {}
    for role in ROLES:
        reference: str = getattr(plan.images, role)
        identifier = selected[role]
        if (
            re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None
            or reference in values
            and values[reference] != identifier
        ):
            raise ValueError("ASC_INSTALL_IMAGE_SELECTION_INVALID")
        values[reference] = identifier
    return values


def select(docker: Docker, plan: Plan) -> dict[str, str]:
    cache: dict[str, str] = {}
    result: dict[str, str] = {}
    for role in ROLES:
        reference: str = getattr(plan.images, role)
        if reference not in cache:
            cache[reference] = docker.image(
                reference, production=plan.environment == "production"
            )
        result[role] = cache[reference]
    references(plan, result)
    return result


def render(model: dict[str, Any], plan: Plan, selected: dict[str, str]) -> None:
    values = references(plan, selected)
    for service in model["services"].values():
        reference = service["image"]
        if reference not in values:
            raise ValueError("ASC_INSTALL_IMAGE_SELECTION_INVALID")
        service["image"] = values[reference]
