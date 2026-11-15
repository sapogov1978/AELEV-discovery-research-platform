#!/usr/bin/env python3
"""Check repository-controlled supply-chain references that can be proven offline."""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

USE = re.compile(r"^\s*-\s+uses:\s+([^\s#]+)", re.MULTILINE)
SHA = re.compile(r"^[^@]+@[0-9a-f]{40}$")
PLATFORM_UI_CLIENT_WHEEL = "aelev_platform_ui_client-1.1.2-py3-none-any.whl"
PLATFORM_UI_CLIENT_SHA256 = (
    "d7fc03eee7df98d906a5390505a15e67c008fbeccd856f73ac0d5c67f62efb86"
)


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    errors: list[str] = []
    references = 0
    for path in sorted((root / ".github/workflows").glob("*.yml")):
        for value in USE.findall(path.read_text(encoding="utf-8")):
            references += 1
            if value.startswith("./"):
                continue
            if SHA.fullmatch(value) is None:
                errors.append(
                    f"GitHub Action is not pinned to a full SHA: {path.name}: {value}"
                )
    active_wheels = set()
    for path in (root / "services").rglob("pyproject.toml"):
        if path.is_relative_to(root / "services/infrastructure") or any(
            part in {".venv", "node_modules"} for part in path.relative_to(root).parts
        ):
            continue  # The locked provider release has its own source verifier.
        configured_clients = re.findall(
            r"vendor/(aelev_platform_ui_client-[0-9.]+-py3-none-any\.whl)",
            path.read_text(encoding="utf-8"),
        )
        active_wheels.update(configured_clients)
        for name in configured_clients:
            artifact = path.parent / "vendor" / name
            if artifact.is_symlink() or not artifact.is_file():
                errors.append(f"missing regular Platform UI client wheel: {artifact}")
            elif (
                hashlib.sha256(artifact.read_bytes()).hexdigest()
                != PLATFORM_UI_CLIENT_SHA256
            ):
                errors.append(
                    f"unexpected Platform UI client artifact digest: {artifact}"
                )
    if active_wheels != {PLATFORM_UI_CLIENT_WHEEL}:
        errors.append(
            f"unexpected active Platform UI client wheels: {sorted(active_wheels)}"
        )
    if errors:
        print("Supply-chain validation failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1
    print(
        f"Supply-chain references passed: {references} pinned workflow uses; "
        "active Platform UI client is exactly 1.1.2 with verified SHA-256"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
