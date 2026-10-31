"""Host selection is byte-preserving, journaled and never performs compose up."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_compose as publication  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


@pytest.fixture
def fixture(tmp_path: Path) -> dict[str, Any]:
    directory = tmp_path / "service"
    directory.mkdir(mode=0o700)
    root = Path(__file__).resolve().parents[2]
    (directory / "compose.yml").write_bytes((root / "compose.yml").read_bytes())
    env = directory / ".env"
    original = (
        b"# original\r\nAELEV_ASC_COMPOSE_PROJECT=asc-fixture\r\n"
        b"AELEV_ASC_TEST='private-fixture-only'\r\n"
    )
    env.write_bytes(original)
    env.chmod(0o600)
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o700)
    model = {
        "name": "asc-fixture",
        "services": {"advance-screening-worker": {"image": "sha256:" + "a" * 64}},
        "volumes": {},
        "networks": {},
    }
    raw = json.dumps(model, sort_keys=True, separators=(",", ":")).encode()
    hashes = {"advance-screening-worker": "b" * 64}
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "project": "asc-fixture",
        "daemon_id": "fixture-engine",
        "code": "ASC_INSTALL_COMPOSE_PUBLICATION_PREPARED",
        "generation": "c" * 64,
        "activation_sha256": "d" * 64,
        "recipe_sha256": hashlib.sha256(raw).hexdigest(),
        "recipe_base64": base64.b64encode(raw).decode(),
        "entry_sha256": hashlib.sha256(
            (directory / "compose.yml").read_bytes()
        ).hexdigest(),
        "service_hashes": hashes,
        "predecessors_removed": True,
        "recovery_transferred": True,
        "installation_ready": False,
        "queue_resumed": False,
    }
    client = Mock(
        spec=RecoveryOperator,
        project="asc-fixture",
        daemon="fixture-engine",
        cache=cache,
    )
    calls: list[tuple[str, ...]] = []

    def command(*args: str) -> bytes:
        calls.append(args)
        if args[0] == "info":
            return b"fixture-engine\n"
        assert args[0] == "compose" and args[-3:] == ("config", "--hash", "*")
        assert not {"up", "create", "start", "restart", "rm"}.intersection(args)
        return b"advance-screening-worker " + b"b" * 64 + b"\n"

    client.command.side_effect = command
    return dict(
        directory=directory,
        env=env,
        original=original,
        cache=cache,
        raw=raw,
        value=value,
        client=client,
        calls=calls,
    )


def run(data: dict[str, Any]) -> dict[str, Any]:
    return publication.install(
        data["value"], data["client"], INSTALLATION, data["directory"]
    )


def test_selects_only_the_recipe_and_preserves_unrelated_env_bytes(
    fixture: dict[str, Any],
) -> None:
    result = run(fixture)
    assert result["compose_selected"] and not result["installation_ready"]
    assert fixture["env"].read_bytes().startswith(fixture["original"])
    assert fixture["env"].read_bytes().count(publication.KEY) == 1
    assert run(fixture) == result
    root = fixture["cache"] / "compose-publication" / ("c" * 64)
    assert (root / "original.env").read_bytes() == fixture["original"]
    assert (root / "intent.json").is_file() and (root / "complete.json").is_file()
    assert not any("private-fixture-only" in str(c) for c in fixture["calls"])


@pytest.mark.parametrize("quoted", [False, True])
def test_verified_publication_adopts_only_the_legacy_default_project(
    fixture: dict[str, Any], quoted: bool
) -> None:
    value = b"'aelev-advance-screening'" if quoted else b"aelev-advance-screening"
    before = fixture["original"].replace(b"asc-fixture", value)
    fixture["env"].write_bytes(before)
    publication.preflight(fixture["directory"], "asc-fixture", True)
    assert fixture["env"].read_bytes() == before
    result = run(fixture)
    after = fixture["env"].read_bytes()
    assert result["compose_selected"] and after.startswith(fixture["original"])
    assert run(fixture) == result
    root = fixture["cache"] / "compose-publication" / ("c" * 64)
    assert (root / "original.env").read_bytes() == before
    assert json.loads((root / "intent.json").read_bytes())["before_sha256"] == (
        hashlib.sha256(before).hexdigest()
    )


def test_default_project_cannot_be_rebound_outside_verified_publication() -> None:
    raw = b"AELEV_ASC_COMPOSE_PROJECT=aelev-advance-screening\n"
    with pytest.raises(ValueError, match="ENV_SCOPE_INVALID"):
        publication.selected(raw, "asc-fixture", "./runtime/installed/test.json")


def test_default_at_end_of_file_has_one_separator_and_retains_unrelated_bytes() -> None:
    raw = b"# retained\nexport AELEV_ASC_COMPOSE_PROJECT='aelev-advance-screening'"
    after = publication.selected(
        raw, "asc-fixture", "./runtime/installed/test.json", adopt_default_project=True
    )
    assert after == (
        b"# retained\nAELEV_ASC_COMPOSE_PROJECT=asc-fixture\n"
        b"AELEV_ASC_DEPLOYMENT_COMPOSE_FILE='./runtime/installed/test.json'\n"
    )


@pytest.mark.parametrize(
    "raw,project",
    [
        (b"AELEV_ASC_COMPOSE_PROJECT=foreign\n", "asc-fixture"),
        (
            b"AELEV_ASC_COMPOSE_PROJECT=aelev-advance-screening\n"
            b"AELEV_ASC_COMPOSE_PROJECT=aelev-advance-screening\n",
            "asc-fixture",
        ),
        (b"AELEV_ASC_COMPOSE_PROJECT=aelev-advance-screening\n", "foreign/project"),
        (b"AELEV_ASC_COMPOSE_PROJECT=aelev-advance-screening\n", "-invalid"),
    ],
)
def test_default_migration_does_not_adopt_unknown_or_ambiguous_scope(
    raw: bytes, project: str
) -> None:
    with pytest.raises(ValueError, match="ENV_SCOPE_INVALID"):
        publication.selected(
            raw, project, "./runtime/installed/test.json", adopt_default_project=True
        )


def test_invalid_activation_keeps_legacy_project_unchanged(
    fixture: dict[str, Any],
) -> None:
    before = fixture["original"].replace(b"asc-fixture", b"aelev-advance-screening")
    fixture["env"].write_bytes(before)
    fixture["value"]["predecessors_removed"] = False
    with pytest.raises(ValueError, match="EXPORT_INVALID"):
        run(fixture)
    assert fixture["env"].read_bytes() == before


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_reconciles_lost_replace_answer(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch, after: bool, legacy: bool
) -> None:
    if legacy:
        fixture["env"].write_bytes(
            fixture["original"].replace(b"asc-fixture", b"aelev-advance-screening")
        )
    original = os.replace
    once = [False]

    def replace(source: Any, target: Any) -> None:
        if Path(target) == fixture["env"] and not once[0]:
            once[0] = True
            assert (
                fixture["cache"] / "compose-publication" / ("c" * 64) / "intent.json"
            ).is_file()
            if after:
                original(source, target)
            raise OSError("fixture lost acknowledgement")
        original(source, target)

    monkeypatch.setattr(publication.os, "replace", replace)
    with pytest.raises(OSError, match="fixture"):
        run(fixture)
    assert run(fixture)["compose_selected"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("daemon_id", "other"),
        ("recovery_transferred", False),
        ("predecessors_removed", False),
        ("recipe_sha256", "0" * 64),
    ],
)
def test_bad_export_never_changes_selector(
    fixture: dict[str, Any], field: str, value: Any
) -> None:
    fixture["value"][field] = value
    with pytest.raises(ValueError, match="EXPORT_INVALID"):
        run(fixture)
    assert fixture["env"].read_bytes() == fixture["original"]


def test_hash_mismatch_keeps_old_selector(fixture: dict[str, Any]) -> None:
    fixture["value"]["service_hashes"]["advance-screening-worker"] = "f" * 64
    with pytest.raises(ValueError, match="HOST_HASH_MISMATCH"):
        run(fixture)
    assert fixture["env"].read_bytes() == fixture["original"]


def test_unrelated_env_edit_after_completion_is_not_overwritten(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    fixture["env"].write_bytes(fixture["env"].read_bytes() + b"# user edit\n")
    with pytest.raises(ValueError, match="ENV_CHANGED"):
        run(fixture)
    assert fixture["env"].read_bytes().endswith(b"# user edit\n")


@pytest.mark.parametrize(
    "raw",
    [
        b"AELEV_ASC_COMPOSE_PROJECT=asc-fixture\nAELEV_ASC_DEPLOYMENT_COMPOSE_FILE=unknown.json\n",
        b"AELEV_ASC_COMPOSE_PROJECT=asc-fixture\nX='unfinished\n",
        b"AELEV_ASC_COMPOSE_PROJECT=other\n",
    ],
)
def test_unknown_selection_or_ambiguous_env_is_preserved(
    fixture: dict[str, Any], raw: bytes
) -> None:
    fixture["env"].write_bytes(raw)
    with pytest.raises(ValueError):
        run(fixture)
    assert fixture["env"].read_bytes() == raw


def test_symlink_entry_is_rejected(fixture: dict[str, Any]) -> None:
    entry = fixture["directory"] / "compose.yml"
    entry.rename(entry.with_suffix(".saved"))
    entry.symlink_to(entry.with_suffix(".saved"))
    with pytest.raises(ValueError, match="PATH_UNSAFE"):
        run(fixture)


def test_changed_recipe_is_not_repaired(fixture: dict[str, Any]) -> None:
    run(fixture)
    recipe = (
        fixture["directory"] / "runtime/installed" / ("c" * 64) / "runtime.compose.json"
    )
    recipe.write_bytes(b"changed")
    with pytest.raises(ValueError, match="CACHE_CHANGED"):
        run(fixture)


def test_a_new_generation_retains_the_previous_recipe_and_snapshot(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    fixture["value"]["generation"] = "e" * 64
    result = run(fixture)
    assert result["generation"] == "e" * 64
    assert (
        fixture["cache"] / "compose-publication" / ("c" * 64) / "original.env"
    ).read_bytes() == fixture["original"]
    assert (
        fixture["directory"] / "runtime/installed" / ("c" * 64) / "runtime.compose.json"
    ).read_bytes() == fixture["raw"]
