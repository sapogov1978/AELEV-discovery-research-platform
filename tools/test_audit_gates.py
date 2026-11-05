"""Negative proofs for audit gates that must never accept missing evidence."""

from __future__ import annotations

import copy
import unittest
from pathlib import Path

from check_bandit import fingerprint, validate_report
from check_recovery_coverage import FLOORS, validate


class BanditGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.finding = {
            "filename": str(self.root / "tools/example.py"),
            "test_id": "B104",
            "issue_severity": "MEDIUM",
            "line_number": 10,
            "code": '10 host = "0.0.0.0"\n',
        }
        self.report = {
            "results": [self.finding], "errors": [],
            "metrics": {"_totals": {"loc": 1}},
        }
        self.baseline = {
            "schema_version": 2,
            "known_medium_findings": {fingerprint(self.finding, self.root): 1},
        }

    def test_new_location_cannot_replace_a_removed_finding_at_same_count(self) -> None:
        changed = copy.deepcopy(self.report)
        changed["results"][0]["filename"] = str(self.root / "tools/other.py")
        self.assertTrue(validate_report(changed, self.baseline, self.root))

    def test_line_shift_preserves_but_changed_code_invalidates_identity(self) -> None:
        self.finding["code"] = '100 host = "0.0.0.0"\n'
        self.assertFalse(validate_report(self.report, self.baseline, self.root))
        self.finding["code"] = '100 exposed = "0.0.0.0"\n'
        self.assertTrue(validate_report(self.report, self.baseline, self.root))

    def test_duplicate_or_high_finding_always_blocks(self) -> None:
        self.report["results"].append(copy.deepcopy(self.finding))
        self.assertTrue(validate_report(self.report, self.baseline, self.root))
        self.finding["issue_severity"] = "HIGH"
        self.assertTrue(validate_report(self.report, self.baseline, self.root))

    def test_empty_or_analyzer_error_report_cannot_pass(self) -> None:
        self.assertTrue(validate_report({}, self.baseline, self.root))
        self.report["errors"] = [{"reason": "syntax error"}]
        self.assertTrue(validate_report(self.report, self.baseline, self.root))


class RecoveryCoverageGateTest(unittest.TestCase):
    def report(self) -> dict:
        return {
            "meta": {"branch_coverage": True},
            "files": {
                name: {"summary": {
                    "num_statements": 100, "covered_lines": 100,
                    "num_branches": 100, "covered_branches": 100,
                }} for name in FLOORS
            },
        }

    def test_missing_module_or_unmeasured_branches_block(self) -> None:
        report = self.report()
        report["files"].pop("recovery_host.py")
        self.assertTrue(validate(report))
        report = self.report()
        report["meta"]["branch_coverage"] = False
        self.assertTrue(validate(report))

    def test_high_line_coverage_does_not_hide_low_branch_coverage(self) -> None:
        report = self.report()
        report["files"]["recovery.py"]["summary"]["covered_branches"] = 0
        self.assertTrue(validate(report))


if __name__ == "__main__":
    unittest.main()
