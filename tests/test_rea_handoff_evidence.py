from __future__ import annotations

import copy
import unittest

from scripts.rea_handoff_evidence import (
    validate_candidate_row_identity,
    validate_independent_diff_evidence,
)


class ReaHandoffEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.base = "a" * 40
        self.target = "b" * 40
        self.run = {"id": 42, "run_attempt": 2}
        self.receipt = {
            "schema_version": 2, "run_id": 42, "run_attempt": 2,
            "verified_sha": self.target, "base_sha": self.base,
            "identity_outcome": "SUCCESS", "test_outcome": "SUCCESS",
            "risk": "LOW", "rea_finding_count": 0,
            "risk_basis": "trusted_default_branch_scanner_read_only_commit_diff_scan",
            "rea_diff_sha256": "c" * 64,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        }
        self.scan = {
            "schema_version": 1, "scanner": "rea-readonly-diff",
            "complete": True, "status": "PASS", "base_sha": self.base,
            "target_sha": self.target, "diff_sha256": "c" * 64,
            "risk": "LOW", "findings_count": 0, "findings": [],
            "capabilities": {
                "read_only": True, "executes_project_code": False,
                "runs_tests": False, "network_access": False,
                "patches_tasks_hold_merge_deploy": False,
            },
        }

    def validate(self, receipt=None, scan=None, run=None):
        return validate_independent_diff_evidence(
            self.receipt if receipt is None else receipt,
            self.scan if scan is None else scan,
            self.run if run is None else run,
            expected_run_id=42, expected_base_sha=self.base,
            expected_target_sha=self.target,
        )

    def test_accepts_full_sha_bound_scan_and_returns_digest(self):
        self.assertEqual(len(self.validate()), 64)

    def test_rejects_wrong_run_attempt_or_sha(self):
        for field, value in (
            ("run_attempt", 1), ("verified_sha", self.base),
            ("base_sha", self.target), ("rea_diff_sha256", "d" * 64),
        ):
            receipt = copy.deepcopy(self.receipt)
            receipt[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(receipt=receipt)

    def test_rejects_incomplete_findings_and_unsafe_capabilities(self):
        for field, value in (
            ("complete", False), ("status", "FINDINGS"),
            ("findings", [{"severity": "LOW"}]), ("findings_count", 1),
            ("target_sha", self.base),
        ):
            scan = copy.deepcopy(self.scan)
            scan[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(scan=scan)
        scan = copy.deepcopy(self.scan)
        scan["capabilities"]["executes_project_code"] = True
        with self.assertRaisesRegex(ValueError, "capabilities"):
            self.validate(scan=scan)

    def test_rejects_missing_receipt_fields_and_wrong_run_metadata(self):
        for receipt in ({}, {**self.receipt, "rea_finding_count": 1},
                        {**self.receipt, "risk": "MEDIUM"},
                        {**self.receipt, "risk_basis": "untrusted"}):
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                self.validate(receipt=receipt)
        with self.assertRaises(ValueError):
            self.validate(run={"id": 43, "run_attempt": 2})

    def test_rejects_any_authority_flag_not_explicitly_false(self):
        for field in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"):
            receipt = copy.deepcopy(self.receipt)
            receipt[field] = True
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(receipt=receipt)

    def test_candidate_row_requires_task_sha_nonce_and_expected_hold(self):
        row = {
            "task_id": "task-1", "base_sha": self.base,
            "produced_sha": self.target, "run_nonce": "d" * 32,
            "status": "BLOCKED", "exit_code": 1,
            "failure_reason": "rea_artifact_hold", "provisional": True,
            "finalization_state": "PROVISIONAL", "task_completed": False,
            "rea_artifact": {
                "status": "HOLD", "reason_code": "verification_incomplete",
                "tests": "NOT_RUN", "risk": "LOW", "diff_scan": "PASS",
                "stop_state": "INACTIVE", "hold_state": "CLEAR",
                "changed_file_count": 1, "execution_authorized": False,
                "patch_authorized": False, "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            },
            "recovery_ai": {"recorded": False, "status": "PROVISIONAL"},
            "control_tower": {
                "recorded": False,
                "orchestration": {
                    "phase": "PROVISIONAL", "allow_continue": False,
                    "repair_executed": False,
                },
            },
            "instruction_sha256": "e" * 64, "allowed_paths_sha256": "f" * 64,
            "execution_approval": {
                "gate": "PASS", "execution_authorized": True,
                "scope": "execution", "task_id": "task-1", "base_sha": self.base,
                "instruction_sha256": "e" * 64, "allowed_paths_sha256": "f" * 64,
                "consumption": {
                    "gate": "PASS", "reason_code": "approval_consumed_once",
                    "marker_sha": self.base,
                    "marker_ref": "refs/heads/rsi-approval-consumed/" + "a" * 64,
                },
            },
        }
        self.assertEqual(validate_candidate_row_identity(
            row, expected_base_sha=self.base, expected_target_sha=self.target,
        ), "d" * 32)
        row["run_nonce"] = "invalid"
        with self.assertRaises(ValueError):
            validate_candidate_row_identity(
                row, expected_base_sha=self.base, expected_target_sha=self.target,
            )


if __name__ == "__main__":
    unittest.main()
