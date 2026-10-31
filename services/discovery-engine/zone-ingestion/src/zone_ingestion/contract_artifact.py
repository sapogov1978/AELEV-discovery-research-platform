"""Integrity verification for the exported canonical contract artifact."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import cast


def verify_contract_artifact() -> None:
    """Fail closed when the bundled generated contract artifact was changed."""
    root = Path(
        os.getenv(
            "AELEV_ZIS_CONTRACT_ROOT",
            str(Path(__file__).resolve().parents[2] / "contracts"),
        )
    )
    manifest_path = root / "manifest.json"
    expected_manifest = (root / "manifest.sha256").read_text(encoding="utf-8").strip()
    actual_manifest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if actual_manifest != expected_manifest:
        raise RuntimeError("ZIS_CONTRACT_MANIFEST_DIGEST_MISMATCH")
    manifest = cast(
        dict[str, object], json.loads(manifest_path.read_text(encoding="utf-8"))
    )
    files = cast(dict[str, str], manifest["files"])
    for relative, expected in files.items():
        path = root / relative
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        if actual != expected:
            raise RuntimeError(f"ZIS_CONTRACT_ARTIFACT_DIGEST_MISMATCH:{relative}")
