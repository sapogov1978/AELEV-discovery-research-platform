#!/usr/bin/env python3
"""Fail closed when the standalone audit boundary contains excluded material."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


TEXT_SUFFIXES = {
    "",
    ".css",
    ".env",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".mmd",
    ".py",
    ".sh",
    ".sql",
    ".svg",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}

EXCLUDED_DIRECTORIES = {".git", ".mypy_cache", ".pytest_cache", ".ruff_cache", "node_modules", "__pycache__"}

_ENGLISH = [
    "mar" + "ket(?:s|place)?",
    "finan" + "cial",
    "fin" + "ance",
    "trad" + "ing",
    "port" + "folio",
    "cap" + "ital",
    "invest" + "ment",
    "invest" + "or",
    "ven" + "ue",
]
_RUSSIAN = [
    "фин" + "анс",
    "рын" + "ок",
    "рыноч" + "н",
    "торг" + "ов",
    "инв" + "ест",
    "кап" + "итал",
    "порт" + "фел",
    "бир" + "ж",
]
FORBIDDEN = re.compile(
    r"(?i)(?<![a-z])(?:" + "|".join(_ENGLISH) + r")(?![a-z])|" + "|".join(_RUSSIAN)
)


def candidates(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and not any(part in EXCLUDED_DIRECTORIES for part in path.parts)
        and path.suffix.lower() in TEXT_SUFFIXES
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default=".")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    findings: list[str] = []
    for path in candidates(root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_number, line in enumerate(text.splitlines(), 1):
            if FORBIDDEN.search(line):
                findings.append(f"{path.relative_to(root)}:{line_number}")
        if FORBIDDEN.search(path.relative_to(root).as_posix()):
            findings.append(f"{path.relative_to(root)}:path")
    if findings:
        print("Excluded-domain material detected:")
        print("\n".join(findings))
        return 1
    print(f"Boundary scan passed: {len(candidates(root))} text files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
