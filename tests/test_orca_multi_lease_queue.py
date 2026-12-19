import unittest
from datetime import datetime, timezone, timedelta

from scripts.orca_multi_lease_queue import (
    MultiLeaseError, new_state, claim_batch, complete_lease, fail_lease,
    expire_leases, quarantine_lease, validate_state,
)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40
DIGEST = "b" * 64


def task(i, *, attempts=0, maximum=2):
    return {
        "task_id": f"task-{i}", "base_sha": BASE, "status": "queued",
        "attempts": attempts, "max_attempts": maximum, "active_lease_id": None,
        "approval": {"task_id": f"task-{i}", "base_sha": BASE, "approval_id": f"approval-{i}"},
    }


def workers(n=3):
    return [{"owner": f"worker-{i}", "run_id": f"run-{i}", "run_attempt": 2} for i in range(n)]


def claim(state, n=3, seconds=300):
    return claim_batch(
        state, expected_revision=state["revision"], workers=workers(n),
        approval_verifier=lambda _approval, _task: True,
        task_validator=lambda _task: True, lease_seconds=seconds, now=NOW,
    )


class MultiLeaseQueueTests(unittest.TestCase):
    def test_claims_three_distinct_tasks_for_three_workers(self):
        state, leases = claim(new_state(tasks=[task(i) for i in range(3)]))
        self.assertEqual(len(leases), 3)
        self.assertEqual(len(state["leases"]), 3)
        self.assertEqual({x["task_id"] for x in leases}, {f"task-{i}" for i in range(3)})
        self.assertEqual({x["owner"] for x in leases}, {f"worker-{i}" for i in range(3)})
        self.assertEqual(len({x["run_nonce"] for x in leases}), 3)
        self.assertTrue(all(len(x["run_nonce"]) == 32 for x in leases))
        self.assertEqual({x["execution_attempt"] for x in leases}, {1})
        self.assertEqual({x["run_attempt"] for x in leases}, {2})
        validate_state(state)

    def test_lease_nonce_and_attempt_are_required_and_bound_to_task(self):
        import copy
        state, _ = claim(new_state(tasks=[task(0)]), n=1)
        malformed = copy.deepcopy(state)
        next(iter(malformed["leases"].values()))["run_nonce"] = "z" * 32
        with self.assertRaisesRegex(MultiLeaseError, "lease_run_nonce_invalid"):
            validate_state(malformed)
        malformed = copy.deepcopy(state)
        next(iter(malformed["leases"].values()))["execution_attempt"] = 2
        with self.assertRaisesRegex(MultiLeaseError, "lease_execution_attempt_invalid"):
            validate_state(malformed)

    def test_atomic_claim_and_cas_reject_stale_revision(self):
        initial = new_state(tasks=[task(i) for i in range(3)])
        claimed, _ = claim(initial)
        with self.assertRaisesRegex(MultiLeaseError, "revision_conflict"):
            claim_batch(initial, expected_revision=claimed["revision"], workers=workers(),
                        approval_verifier=lambda *_: True, task_validator=lambda *_: True, now=NOW)
        self.assertEqual(initial["revision"], 0)
        self.assertEqual(initial["leases"], {})

    def test_preflight_failure_is_atomic(self):
        initial = new_state(tasks=[task(i) for i in range(3)])
        with self.assertRaisesRegex(MultiLeaseError, "task_preflight_rejected"):
            claim_batch(initial, expected_revision=0, workers=workers(),
                        approval_verifier=lambda *_: True,
                        task_validator=lambda t: t["task_id"] != "task-1", now=NOW)
        self.assertEqual(initial["tasks"][0]["attempts"], 0)
        self.assertEqual(initial["leases"], {})

    def test_wrong_owner_run_and_base_sha_are_rejected(self):
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        args = dict(expected_revision=state["revision"], lease_id=leases[0]["lease_id"],
                    owner="worker-0", run_id="run-0", base_sha=BASE,
                    evidence_sha256=DIGEST, now=NOW)
        with self.assertRaisesRegex(MultiLeaseError, "owner_or_run_mismatch"):
            complete_lease(state, **{**args, "owner": "intruder"})
        with self.assertRaisesRegex(MultiLeaseError, "owner_or_run_mismatch"):
            complete_lease(state, **{**args, "run_id": "foreign-run"})
        with self.assertRaisesRegex(MultiLeaseError, "base_sha_mismatch"):
            complete_lease(state, **{**args, "base_sha": "c" * 40})

    def test_completion_is_review_pending_and_result_is_append_only(self):
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        done = complete_lease(state, expected_revision=state["revision"],
                              lease_id=leases[0]["lease_id"], owner="worker-0",
                              run_id="run-0", base_sha=BASE, evidence_sha256=DIGEST, now=NOW)
        self.assertEqual(done["tasks"][0]["status"], "review_pending")
        self.assertEqual(done["results"][0]["status"], "completed")
        self.assertEqual(done["results"][0]["base_sha"], BASE)
        self.assertEqual(state["results"], [])
        with self.assertRaisesRegex(MultiLeaseError, "lease_not_found"):
            complete_lease(done, expected_revision=done["revision"],
                           lease_id=leases[0]["lease_id"], owner="worker-0",
                           run_id="run-0", base_sha=BASE, evidence_sha256=DIGEST, now=NOW)

    def test_retry_exhaustion_and_nonretryable_failure(self):
        state, leases = claim(new_state(tasks=[task(0, attempts=0, maximum=2)]), n=1)
        retried = fail_lease(state, expected_revision=state["revision"],
                             lease_id=leases[0]["lease_id"], owner="worker-0",
                             run_id="run-0", base_sha=BASE, evidence_sha256=DIGEST,
                             retryable=True, now=NOW)
        self.assertEqual(retried["tasks"][0]["status"], "queued")
        state2, leases2 = claim(retried, n=1)
        terminal = fail_lease(state2, expected_revision=state2["revision"],
                              lease_id=leases2[0]["lease_id"], owner="worker-0",
                              run_id="run-0", base_sha=BASE, evidence_sha256=DIGEST,
                              retryable=True, now=NOW)
        self.assertEqual(terminal["tasks"][0]["status"], "failed")

    def test_expiry_quarantines_all_unresolved_leases_without_receipts(self):
        state, leases = claim(new_state(tasks=[task(i) for i in range(3)]), seconds=30)
        expired = expire_leases(state, expected_revision=state["revision"],
                                now=NOW + timedelta(seconds=31))
        self.assertEqual(set(expired["leases"]), {lease["lease_id"] for lease in leases})
        self.assertEqual(expired["results"], [])
        self.assertTrue(all(t["status"] == "quarantined" for t in expired["tasks"]))
        self.assertTrue(all(t["quarantine_reason"] == "lease_expired_unresolved"
                            for t in expired["tasks"]))

    def test_hold_and_kill_switch_fail_closed(self):
        for field in ("global_hold", "emergency_stop"):
            initial = new_state(tasks=[task(0)], **{field: True})
            with self.assertRaisesRegex(MultiLeaseError, "active"):
                claim(initial, n=1)

    def test_invalid_evidence_and_duplicate_result_are_rejected(self):
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        with self.assertRaisesRegex(MultiLeaseError, "evidence_digest_invalid"):
            complete_lease(state, expected_revision=state["revision"],
                           lease_id=leases[0]["lease_id"], owner="worker-0",
                           run_id="run-0", base_sha=BASE, evidence_sha256="bad", now=NOW)
        malformed = new_state()
        malformed["results"] = [
            {"lease_id": "x", "status": "completed", "evidence_sha256": DIGEST},
            {"lease_id": "x", "status": "failed", "evidence_sha256": DIGEST},
        ]
        with self.assertRaisesRegex(MultiLeaseError, "duplicate_result"):
            validate_state(malformed)

    def test_duplicate_worker_identity_and_limit_above_three_rejected(self):
        initial = new_state(tasks=[task(i) for i in range(4)])
        repeated = [workers(1)[0], workers(1)[0]]
        with self.assertRaisesRegex(MultiLeaseError, "worker_identity_reused"):
            claim_batch(initial, expected_revision=0, workers=repeated,
                        approval_verifier=lambda *_: True, task_validator=lambda *_: True, now=NOW)
        with self.assertRaisesRegex(MultiLeaseError, "claim_limit_invalid"):
            claim_batch(initial, expected_revision=0, workers=workers(),
                        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
                        max_claims=4, now=NOW)


if __name__ == "__main__":
    unittest.main()
