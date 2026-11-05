#!/usr/bin/env python3
"""Run pinned Bandit scope and reject new medium or any high findings."""

from __future__ import annotations

import collections
import json
import subprocess
import sys
import tempfile
from pathlib import Path

EXCLUDED_PARTS = {"test", "tests", "__pycache__", "runtime", "obsolete"}


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    baseline_path = root / "docs/audit/bandit-baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    expected_version = baseline.get("bandit_version")
    version = subprocess.run(
        ["bandit", "--version"], capture_output=True, text=True, check=True
    ).stdout
    if not isinstance(expected_version, str) or expected_version not in version:
        print(
            f"Bandit version mismatch: expected {expected_version!r}, "
            f"got {version!r}"
        )
        return 1
    files = sorted(
        path
        for base in (root / "services", root / "tools")
        for path in base.rglob("*.py")
        if not EXCLUDED_PARTS.intersection(path.relative_to(root).parts)
        and not path.name.startswith("test_")
        and not path.name.endswith("_sandbox.py")
    )
    with tempfile.TemporaryDirectory(prefix="drp-bandit-") as directory:
        report = Path(directory) / "bandit.json"
        subprocess.run(
            ["bandit", "-f", "json", "-o", str(report), *(str(path) for path in files)],
            check=False,
        )
        results = json.loads(report.read_text(encoding="utf-8")).get("results", [])
    high = [result for result in results if result.get("issue_severity") == "HIGH"]
    medium = collections.Counter(
        str(result.get("test_id"))
        for result in results
        if result.get("issue_severity") == "MEDIUM"
    )
    limits = baseline.get("maximum_medium_findings")
    errors: list[str] = []
    if high:
        errors.extend(
            f"HIGH {item.get('test_id')} {item.get('filename')}:"
            f"{item.get('line_number')}"
            for item in high
        )
    if not isinstance(limits, dict):
        errors.append("Bandit baseline limits are invalid")
        limits = {}
    for test_id, count in sorted(medium.items()):
        entry = limits.get(test_id)
        maximum = entry.get("count") if isinstance(entry, dict) else None
        if not isinstance(maximum, int) or count > maximum:
            errors.append(
                f"{test_id}: {count} medium findings exceed baseline {maximum!r}"
            )
    for test_id, entry in limits.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("disposition"), str):
            errors.append(f"{test_id}: baseline lacks disposition")
    if errors:
        print("Bandit regression gate failed:")
        print("\n".join(f"- {error}" for error in errors))
        return 1
    rendered = ", ".join(f"{key}={value}" for key, value in sorted(medium.items()))
    print(f"Bandit regression gate passed for {len(files)} files: {rendered}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
