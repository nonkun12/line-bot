import copy
import unittest
from datetime import datetime, timezone

from scripts.orca_multi_lease_expiry_reconciliation import reconcile_expired_source_run
from scripts.orca_multi_lease_queue import (
    MultiLeaseError,
    expire_source_run_leases,
    new_state,
    validate_state,
)

SOURCE_RUN_ID = "52942907921"
SOURCE_ATTEMPT = 1
SOURCE_WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
SOURCE_REPOSITORY = "nonkun12/line-bot"
SOURCE_SHA = "c" * 40
TASK_IDS = [
    "agent-event-id-length-boundary-20261231",
    "agent-parent-task-id-length-boundary-20261231",
    "agent-role-length-boundary-20261231",
]
NOW = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)


def source_state(*, one_unexpired=False):
    tasks = []
    leases = {}
    for index, task_id in enumerate(TASK_IDS):
        lease_id = f"{index + 1:064x}"
        tasks.append({
            "task_id": task_id,
            "base_sha": SOURCE_SHA,
            "status": "leased",
            "attempts": 1,
            "max_attempts": 1,
            "active_lease_id": lease_id,
        })
        leases[lease_id] = {
            "lease_id": lease_id,
            "task_id": task_id,
            "owner": f"worker-{index + 1}",
            "run_id": f"{SOURCE_RUN_ID}:{index + 1}",
            "attempt": 1,
            "base_sha": SOURCE_SHA,
            "expires_at": (
                "2027-01-01T00:01:00Z" if one_unexpired and index == 2
                else "2026-12-31T10:08:23.866653Z"
            ),
            "source_run_id": SOURCE_RUN_ID,
            "source_run_attempt": SOURCE_ATTEMPT,
            "source_workflow": SOURCE_WORKFLOW,
            "source_repository": SOURCE_REPOSITORY,
        }
    state = new_state(tasks=tasks)
    state["leases"] = leases
    validate_state(state)
    return state


def expire(state, **overrides):
    args = {
        "expected_revision": state["revision"],
        "source_run_id": SOURCE_RUN_ID,
        "source_run_attempt": SOURCE_ATTEMPT,
        "source_workflow": SOURCE_WORKFLOW,
        "source_repository": SOURCE_REPOSITORY,
        "base_sha": SOURCE_SHA,
        "task_ids": TASK_IDS,
        "now": NOW,
    }
    args.update(overrides)
    return expire_source_run_leases(state, **args)


class FakeStore:
    def __init__(self, state):
        self.ref_sha = "a" * 40
        self.state = copy.deepcopy(state)

    def load(self):
        return self.ref_sha, copy.deepcopy(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        if expected_ref_sha != self.ref_sha:
            raise AssertionError("unexpected CAS ref")
        self.state = copy.deepcopy(new_state)
        self.ref_sha = "b" * 40
        return self.ref_sha


class ExpireSourceRunLeasesTests(unittest.TestCase):
    def test_reconciliation_persists_and_reads_back_exact_three_holds(self):
        store = FakeStore(source_state())
        result = reconcile_expired_source_run(
            store=store,
            source_run_id=SOURCE_RUN_ID,
            source_run_attempt=SOURCE_ATTEMPT,
            source_workflow=SOURCE_WORKFLOW,
            source_repository=SOURCE_REPOSITORY,
            source_sha=SOURCE_SHA,
            now=NOW,
        )
        self.assertEqual(result["status"], "THREE_EXPIRED_LEASES_RECONCILED_HOLD")
        self.assertEqual(result["receipt_count"], 3)
        self.assertEqual(result["queue_revision"], 1)
        self.assertEqual(result["queue_ref_sha"], "b" * 40)
        self.assertFalse(result["workers_started"])
        self.assertFalse(result["retry_authorized"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(len(store.state["results"]), 3)

    def test_single_worker_source_run_is_not_a_multi_lease_batch_and_does_not_mutate(self):
        initial = new_state()
        store = FakeStore(initial)
        before = copy.deepcopy(store.state)
        ref_before = store.ref_sha
        result = reconcile_expired_source_run(
            store=store,
            source_run_id=SOURCE_RUN_ID,
            source_run_attempt=SOURCE_ATTEMPT,
            source_workflow=SOURCE_WORKFLOW,
            source_repository=SOURCE_REPOSITORY,
            source_sha=SOURCE_SHA,
            now=NOW,
        )
        self.assertEqual(result["status"], "NOT_MULTI_LEASE_SOURCE")
        self.assertEqual(result["lease_count"], 0)
        self.assertFalse(result["workers_started"])
        self.assertFalse(result["retry_authorized"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(store.state, before)
        self.assertEqual(store.ref_sha, ref_before)

    def test_expires_exact_three_provenance_matched_leases_as_human_hold(self):
        initial = source_state()
        result = expire(initial)

        self.assertEqual(result["revision"], 1)
        self.assertEqual(result["leases"], {})
        self.assertEqual([task["status"] for task in result["tasks"]], ["failed"] * 3)
        self.assertEqual({row["task_id"] for row in result["results"]}, set(TASK_IDS))
        self.assertEqual({row["status"] for row in result["results"]}, {"expired"})
        for row in result["results"]:
            hold = row["recovery_ai_hold"]
            self.assertEqual(hold["decision"], "HOLD")
            self.assertEqual(hold["reason_code"], "worker_lease_expired")
            self.assertTrue(hold["requires_human"])
            for key in (
                "retry_authorized", "resume_authorized", "hold_clear_authorized",
                "execution_authorized", "patch_authorized", "merge_deploy_authorized",
            ):
                self.assertIs(hold[key], False)
        self.assertEqual(initial["revision"], 0)
        self.assertEqual(len(initial["leases"]), 3)
        validate_state(result)

    def test_rejects_wrong_source_identity_and_task_set_without_mutation(self):
        cases = [
            {"source_run_id": "52942907922"},
            {"source_run_attempt": 2},
            {"source_workflow": ".github/workflows/other.yml"},
            {"source_repository": "other/repo"},
            {"base_sha": "d" * 40},
            {"task_ids": TASK_IDS[:2]},
            {"task_ids": [TASK_IDS[0], TASK_IDS[1], TASK_IDS[1]]},
            {"expected_revision": 1},
        ]
        for override in cases:
            with self.subTest(override=override):
                initial = source_state()
                before = copy.deepcopy(initial)
                with self.assertRaises(MultiLeaseError):
                    expire(initial, **override)
                self.assertEqual(initial, before)

    def test_one_unexpired_lease_blocks_the_entire_batch(self):
        initial = source_state(one_unexpired=True)
        before = copy.deepcopy(initial)
        with self.assertRaisesRegex(MultiLeaseError, "source_run_expiry_lease_not_terminal"):
            expire(initial)
        self.assertEqual(initial, before)

    def test_unrelated_run_leases_are_not_touched(self):
        initial = source_state()
        other_id = "f" * 64
        initial["tasks"].append({
            "task_id": "unrelated-task",
            "base_sha": "d" * 40,
            "status": "leased",
            "attempts": 1,
            "max_attempts": 2,
            "active_lease_id": other_id,
        })
        initial["leases"][other_id] = {
            "lease_id": other_id,
            "task_id": "unrelated-task",
            "owner": "other-worker",
            "run_id": "other-run",
            "attempt": 1,
            "base_sha": "d" * 40,
            "expires_at": "2026-12-31T10:00:00Z",
            "source_run_id": "52942900000",
            "source_run_attempt": 1,
            "source_workflow": SOURCE_WORKFLOW,
            "source_repository": SOURCE_REPOSITORY,
        }
        validate_state(initial)

        result = expire(initial)
        self.assertIn(other_id, result["leases"])
        self.assertEqual(result["leases"][other_id]["task_id"], "unrelated-task")
        self.assertEqual(result["tasks"][-1]["status"], "leased")
        self.assertEqual(len(result["results"]), 3)
        validate_state(result)


if __name__ == "__main__":
    unittest.main()
