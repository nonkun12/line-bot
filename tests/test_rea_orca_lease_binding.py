from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone

from scripts.rea_handoff_evidence import validate_orca_lease_binding


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


class OrcaLeaseBindingTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "task_id": "task-1", "base_sha": "a" * 40,
            "produced_sha": "b" * 40, "source_run_id": 123,
            "source_run_attempt": 2,
            "orca_lease": {
                "lease_id": "c" * 64, "owner": "github-actions",
                "run_id": "123", "expires_at": "2026-12-10T12:30:00Z",
                "source_run_attempt": 2,
            },
        }
        self.state = {
            "global_hold": False, "emergency_stop": False,
            "active_lease": {
                "task_id": "task-1", "owner": "github-actions",
                "run_id": "123", "lease_id": "c" * 64,
                "expires_at": "2026-12-10T12:30:00Z",
            },
            "tasks": [{"task_id": "task-1", "base_sha": "a" * 40, "status": "claimed"}],
        }

    def validate(self, row=None, state=None, now=NOW):
        return validate_orca_lease_binding(
            self.row if row is None else row,
            self.state if state is None else state,
            now=now,
        )

    def test_accepts_exact_live_task_lease_binding(self):
        result = self.validate()
        self.assertEqual(result["lease_id"], "c" * 64)
        self.assertEqual(result["task_id"], "task-1")

    def test_rejects_mismatched_or_replayed_lease_identity(self):
        for key, value in (("lease_id", "d" * 64), ("owner", "other"),
                           ("run_id", "999"), ("source_run_attempt", 1)):
            row = copy.deepcopy(self.row)
            row["orca_lease"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.validate(row=row)
        state = copy.deepcopy(self.state)
        state["active_lease"]["lease_id"] = "d" * 64
        with self.assertRaises(ValueError):
            self.validate(state=state)

    def test_rejects_expired_missing_or_held_state(self):
        with self.assertRaisesRegex(ValueError, "expired"):
            self.validate(now=datetime(2026, 12, 10, 12, 31, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            self.validate(row={**self.row, "orca_lease": None})
        state = copy.deepcopy(self.state)
        state["global_hold"] = True
        with self.assertRaises(ValueError):
            self.validate(state=state)
        state = copy.deepcopy(self.state)
        state["tasks"][0]["status"] = "review_pending"
        with self.assertRaises(ValueError):
            self.validate(state=state)


if __name__ == "__main__":
    unittest.main()
