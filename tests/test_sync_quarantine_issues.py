from __future__ import annotations

import unittest

from scripts.sync_quarantine_issues import make_fingerprint, plan_actions


class QuarantineIssueSyncTests(unittest.TestCase):
    def finding(self, **overrides):
        value = {
            "file": "tests/test_example.py",
            "line": 10,
            "node": "test_example",
            "kind": "EXPIRED",
            "severity": "FAIL",
            "message": "marker expired",
        }
        value.update(overrides)
        return value

    def test_fingerprint_ignores_line_and_message(self):
        first = self.finding()
        second = self.finding(line=99, message="different wording")
        self.assertEqual(make_fingerprint(first), make_fingerprint(second))

    def test_duplicate_findings_create_only_one_issue_action(self):
        report = {"as_of": "2026-12-24", "findings": [
            self.finding(line=10), self.finding(line=11, message="duplicate")
        ]}
        actions = plan_actions(report, {})
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].action, "CREATE")

    def test_existing_fingerprint_becomes_comment(self):
        finding = self.finding()
        fp = make_fingerprint(finding)
        actions = plan_actions(
            {"as_of": "2026-12-24", "findings": [finding]},
            {fp: {"number": 42, "title": "existing"}},
        )
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].action, "COMMENT")
        self.assertEqual(actions[0].issue_number, 42)

    def test_resolved_finding_is_comment_candidate_never_close(self):
        fp = make_fingerprint(self.finding())
        actions = plan_actions(
            {"as_of": "2026-12-24", "findings": []},
            {fp: {"number": 42, "title": "existing"}},
            close_resolved=True,
        )
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].action, "CLOSE_CANDIDATE")
        self.assertIn("自動クローズは行いません", actions[0].body)

    def test_warning_is_ignored_by_default(self):
        report = {"as_of": "2026-12-24", "findings": [
            self.finding(kind="EXPIRING_SOON", severity="WARN")
        ]}
        self.assertEqual(plan_actions(report, {}), [])
        self.assertEqual(len(plan_actions(report, {}, include_warnings=True)), 1)

    def test_expired_is_included_even_if_severity_is_missing(self):
        report = {"as_of": "2026-12-24", "findings": [
            self.finding(kind="EXPIRED", severity="")
        ]}
        self.assertEqual(len(plan_actions(report, {})), 1)


if __name__ == "__main__":
    unittest.main()
