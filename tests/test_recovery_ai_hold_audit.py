import unittest

from scripts.recovery_ai_hold_audit import audit_holds


class RecoveryAIHoldAuditTests(unittest.TestCase):
    def test_classifies_known_and_legacy_holds_without_mutating_authority(self):
        catalog = {"tasks": [
            {"id": "task-held", "execution_approved": True, "allowed_paths": ["tests/test_x.py"]},
            {"id": "task-legacy", "execution_approved": False, "allowed_paths": ["tests/test_y.py"]},
        ]}
        state = {"completed": [], "recovery_ai": {"schema_version": 1, "tasks": {
            "task-held": {"held": True, "hold_reason": "non_repairable_failure",
                          "last_category": "invalid_task", "consecutive_failures": 1},
            "task-legacy": {"held": True, "last_category": "unknown"},
            "task-active": {"held": False},
        }}}
        report = audit_holds(catalog, state)
        self.assertEqual(report["held_task_count"], 2)
        self.assertEqual(report["classification_counts"], {
            "human_review_required": 1,
            "legacy_hold_evidence_required": 1,
        })
        self.assertEqual(report["holds_cleared"], 0)
        self.assertEqual(report["tasks_approved"], 0)
        self.assertTrue(all(row["queue_eligible"] is False for row in report["tasks"]))

    def test_completed_and_missing_catalog_tasks_remain_ineligible(self):
        catalog = {"tasks": [
            {"id": "task-complete", "execution_approved": True, "allowed_paths": ["tests/test_x.py"]},
        ]}
        state = {"completed": ["task-complete"], "recovery_ai": {"schema_version": 1, "tasks": {
            "task-complete": {"held": True, "hold_reason": "repair_budget_exhausted"},
            "task-removed": {"held": True},
        }}}
        rows = {row["task_id"]: row for row in audit_holds(catalog, state)["tasks"]}
        self.assertTrue(rows["task-complete"]["completed"])
        self.assertTrue(rows["task-complete"]["execution_approved"])
        self.assertFalse(rows["task-complete"]["queue_eligible"])
        self.assertFalse(rows["task-removed"]["catalog_present"])
        self.assertFalse(rows["task-removed"]["queue_eligible"])

    def test_invalid_recovery_state_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "invalid_recovery_ai_state"):
            audit_holds({"tasks": []}, {"recovery_ai": {"schema_version": 2, "tasks": {}}})

    def test_duplicate_catalog_ids_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "duplicate_catalog_task_id"):
            audit_holds({"tasks": [{"id": "dup"}, {"id": "dup"}]},
                        {"recovery_ai": {"schema_version": 1, "tasks": {}}})


if __name__ == "__main__":
    unittest.main()
