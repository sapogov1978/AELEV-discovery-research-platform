"""Immutable image selection is explicit, bound and does not change old defaults."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan
from test_installation_preparation import setup

from advance_screening.installation_plan import Plan
from advance_screening.installation_preparation import (
    Preparation,
    artifacts,
    preparation_plan,
)
from advance_screening.installation_selection import ROLES, references, select
from advance_screening.json_codec import encode


def images() -> dict[str, str]:
    return {
        role: "sha256:" + character * 64
        for role, character in zip(ROLES, "abcd", strict=True)
    }


def test_selection_resolves_each_reference_once_and_preserves_production_gate() -> None:
    raw = public_plan()
    raw["images"]["ui"] = raw["images"]["runtime"]
    plan = Plan.model_validate(raw)
    docker = Mock()
    docker.image.return_value = "sha256:" + "a" * 64
    assert set(select(docker, plan)) == set(ROLES)
    assert docker.image.call_count == 3
    assert all(
        call.kwargs == {"production": False} for call in docker.image.call_args_list
    )


@pytest.mark.parametrize("defect", ["missing", "extra", "tag", "conflicting"])
def test_selection_rejects_incomplete_or_inconsistent_ids(defect: str) -> None:
    raw = public_plan()
    selected = images()
    if defect == "missing":
        del selected["ui"]
    elif defect == "extra":
        selected["foreign"] = "sha256:" + "a" * 64
    elif defect == "tag":
        selected["runtime"] = "aelev/runtime:mutable"
    else:
        raw["images"]["ui"] = raw["images"]["runtime"]
    with pytest.raises(ValueError, match="SELECTION_INVALID"):
        references(Plan.model_validate(raw), selected)


def test_compiled_images_and_manifest_bind_the_selected_ids() -> None:
    plan = Plan.model_validate(public_plan())
    selected = images()
    files, _ = artifacts(plan, selected_images=selected)
    services = json.loads(files["control.compose.json"])["services"]
    # The operator image is frozen too, but it is not a runtime service.
    assert set(service["image"] for service in services.values()) == {
        selected[role] for role in ("runtime", "ui", "sender")
    }
    manifest = json.loads(files["configuration-manifest.json"])
    assert (
        manifest["control.compose.json"]
        == hashlib.sha256(files["control.compose.json"]).hexdigest()
    )
    assert "selected_images" not in preparation_plan(plan, selected["installer"])
    assert (
        preparation_plan(plan, selected["installer"], selected_images=selected)[
            "selected_images"
        ]
        == selected
    )


def test_unbound_selection_is_rejected_before_mutation(tmp_path: Path) -> None:
    preparation, engine = setup(tmp_path)
    selected = images()
    selected["installer"] = preparation.helper_image
    before = len(engine.commands)
    with pytest.raises(ValueError, match="SELECTION_NOT_BOUND"):
        Preparation(
            preparation.plan,
            preparation.docker,
            preparation.journal,
            preparation.helper_image,
            selected_images=selected,
        )
    assert len(engine.commands) == before
    preparation.journal.binding["plan_digest"] = hashlib.sha256(
        encode(
            preparation_plan(
                preparation.plan, preparation.helper_image, selected_images=selected
            )
        )
    ).hexdigest()
    bound = Preparation(
        preparation.plan,
        preparation.docker,
        preparation.journal,
        preparation.helper_image,
        selected_images=selected,
    )
    assert bound.files == artifacts(preparation.plan, selected_images=selected)[0]
    selected["installer"] = "sha256:" + "e" * 64
    with pytest.raises(ValueError, match="SELECTION_NOT_BOUND"):
        Preparation(
            preparation.plan,
            preparation.docker,
            preparation.journal,
            preparation.helper_image,
            selected_images=selected,
        )
