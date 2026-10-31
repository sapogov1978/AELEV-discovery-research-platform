"""Keep historical umbrella names out of current ownership and UI descriptions."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

GROUP = Path(__file__).resolve().parents[1]
REPOSITORY = GROUP.parents[1]
RETIRED = re.compile(
    r"Discovery (?:Registry(?: Engine)?|(?:&|and) Registry(?: Platform| Graph)?)"
)


class CurrentTerminologyTest(unittest.TestCase):
    def test_current_service_presentations_and_ui_use_current_names(self) -> None:
        paths = [GROUP / "README.md", GROUP / "SPEC.md"]
        for owner in (
            "zone-ingestion",
            "base-screening",
            "advance-screening",
            "deep-screening",
        ):
            paths.extend(GROUP / owner / name for name in ("README.md", "SPEC.md"))
        paths.extend(
            GROUP / owner / "ui/src/App.tsx"
            for owner in ("base-screening", "advance-screening")
        )
        for path in paths:
            with self.subTest(path=str(path.relative_to(GROUP))):
                self.assertIsNone(RETIRED.search(path.read_text()))

    @unittest.skipUnless(
        (REPOSITORY / "AGENTS.md").exists(),
        "repository documentation is not distributed with an extracted owner",
    )
    def test_current_normative_documentation_does_not_restore_the_umbrella(
        self,
    ) -> None:
        paths = [
            REPOSITORY / "AGENTS.md",
            REPOSITORY / "docs/02-glossary.md",
            REPOSITORY / "docs/03-system-overview.md",
        ]
        for directory in (
            "docs/architecture",
            "docs/api",
            "docs/specifications",
            "codegen",
        ):
            paths.extend(
                p
                for p in (REPOSITORY / directory).rglob("*")
                if p.is_file()
                and p.suffix in {".md", ".mmd", ".json"}
                and "obsolete" not in p.parts
            )
        for path in paths:
            with self.subTest(path=str(path.relative_to(REPOSITORY))):
                self.assertIsNone(RETIRED.search(path.read_text()))

    @unittest.skipUnless(
        (REPOSITORY / "docs/architecture").exists(),
        "repository documentation is not distributed with an extracted owner",
    )
    def test_superseded_architecture_is_archived_and_current_group_is_not_an_owner(
        self,
    ) -> None:
        architecture = REPOSITORY / "docs/architecture"
        self.assertFalse((architecture / "05-discovery-registry.md").exists())
        self.assertTrue((architecture / "obsolete/05-discovery-registry.md").is_file())
        self.assertTrue((architecture / "05-discovery-services.md").is_file())
        for diagram in ("system-context.mmd", "architecture.mmd"):
            source = (architecture / "diagrams" / diagram).read_text()
            match = re.search(
                r"subgraph discovery(?:_group)?\[.+?\n(.*?)\n    end", source, re.S
            )
            self.assertIsNotNone(match)
            assert match
            block = match.group(1)
            for owner in (
                "Zone Ingestion",
                "Base Screening",
                "Advance Screening",
                "Deep Screening",
            ):
                self.assertIn(owner, block)
            self.assertNotIn("Connector Builder", block)
            self.assertNotIn("Connector Review", block)


if __name__ == "__main__":
    unittest.main()
