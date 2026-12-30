import unittest
from datetime import datetime, timezone, timedelta

from scripts.orca_multi_lease_queue import (
    MultiLeaseError, new_state, claim_batch, complete_lease, fail_lease,
    expire_leases, validate_state,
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
    return [{"owner": f"worker-{i}", "run_id": f"run-{i}"} for i in range(n)]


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
        validate_state(state)

    def test_explicit_task_ids_claim_only_requested_tasks_in_requested_order(self):
        initial = new_state(tasks=[task("old-0"), task("wanted-0"), task("old-1"), task("wanted-1"), task("wanted-2")])
        claimed, leases = claim_batch(
            initial, expected_revision=0, workers=workers(),
            approval_verifier=lambda *_: True, task_validator=lambda *_: True,
            task_ids=["task-wanted-2", "task-wanted-0", "task-wanted-1"], now=NOW,
        )
        self.assertEqual([lease["task_id"] for lease in leases], ["task-wanted-2", "task-wanted-0", "task-wanted-1"])
        self.assertEqual([row["status"] for row in claimed["tasks"] if row["task_id"].startswith("task-old-")], ["queued", "queued"])
        self.assertEqual([row["attempts"] for row in claimed["tasks"] if row["task_id"].startswith("task-old-")], [0, 0])

    def test_explicit_task_ids_reject_missing_or_duplicate_targets_atomically(self):
        initial = new_state(tasks=[task("wanted-0"), task("wanted-1"), task("wanted-2")])
        for ids, reason in ((["task-wanted-0", "task-wanted-1", "task-missing"], "claim_requested_task_not_queued"),
                            (["task-wanted-0", "task-wanted-0", "task-wanted-2"], "claim_task_id_set_invalid")):
            with self.subTest(ids=ids):
                with self.assertRaisesRegex(MultiLeaseError, reason):
                    claim_batch(initial, expected_revision=0, workers=workers(),
                                approval_verifier=lambda *_: True, task_validator=lambda *_: True,
                                task_ids=ids, now=NOW)
                self.assertEqual(initial["revision"], 0)
                self.assertTrue(all(row["status"] == "queued" for row in initial["tasks"]))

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

    def test_expiry_recovers_all_leases_and_records_receipts(self):
        state, leases = claim(new_state(tasks=[task(i) for i in range(3)]), seconds=30)
        expired = expire_leases(state, expected_revision=state["revision"],
                                now=NOW + timedelta(seconds=31))
        self.assertEqual(expired["leases"], {})
        self.assertEqual(len(expired["results"]), 3)
        self.assertTrue(all(x["status"] == "expired" for x in expired["results"]))
        self.assertTrue(all(t["status"] == "queued" for t in expired["tasks"]))
        for receipt in expired["results"]:
            hold = receipt["recovery_ai_hold"]
            self.assertEqual(hold["decision"], "HOLD")
            self.assertEqual(hold["reason_code"], "worker_lease_expired")
            self.assertEqual(hold["fingerprint"], receipt["evidence_sha256"])
            self.assertTrue(hold["requires_human"])
            for key in ("retry_authorized", "resume_authorized", "hold_clear_authorized",
                        "execution_authorized", "patch_authorized", "merge_deploy_authorized"):
                self.assertFalse(hold[key])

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


    def test_source_run_provenance_is_copied_to_failure_receipt(self):
        worker = {
            "owner": "worker-0", "run_id": "run-0",
            "source_run_id": "700001", "source_run_attempt": 2,
            "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
            "source_repository": "nonkun12/line-bot",
        }
        state, leases = claim_batch(
            new_state(tasks=[task(0)]), expected_revision=0, workers=[worker],
            approval_verifier=lambda *_: True, task_validator=lambda *_: True, now=NOW,
        )
        self.assertEqual(leases[0]["source_run_id"], "700001")
        failed = fail_lease(
            state, expected_revision=state["revision"], lease_id=leases[0]["lease_id"],
            owner="worker-0", run_id="run-0", base_sha=BASE,
            evidence_sha256=DIGEST, now=NOW,
        )
        receipt = failed["results"][0]
        self.assertEqual(receipt["source_run_id"], "700001")
        self.assertEqual(receipt["source_run_attempt"], 2)
        self.assertEqual(receipt["source_workflow"], worker["source_workflow"])
        self.assertEqual(receipt["source_repository"], "nonkun12/line-bot")

    def test_failure_receipt_atomically_contains_recovery_ai_hold_without_authority(self):
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        failed = fail_lease(
            state, expected_revision=state["revision"], lease_id=leases[0]["lease_id"],
            owner="worker-0", run_id="run-0", base_sha=BASE,
            evidence_sha256=DIGEST, now=NOW,
        )
        hold = failed["results"][0]["recovery_ai_hold"]
        self.assertEqual(hold["decision"], "HOLD")
        self.assertEqual(hold["fingerprint"], DIGEST)
        self.assertTrue(hold["requires_human"])
        for key in ("retry_authorized", "resume_authorized", "hold_clear_authorized",
                    "execution_authorized", "patch_authorized", "merge_deploy_authorized"):
            self.assertFalse(hold[key])
        self.assertEqual(failed["revision"], state["revision"] + 1)
        self.assertEqual(failed["tasks"][0]["status"], "failed")

    def test_partial_or_invalid_source_run_provenance_is_rejected(self):
        for worker in (
            {"owner": "worker-0", "run_id": "run-0", "source_run_id": "700001"},
            {"owner": "worker-0", "run_id": "run-0", "source_run_id": "700001",
             "source_run_attempt": 0, "source_workflow": "workflow.yml",
             "source_repository": "nonkun12/line-bot"},
        ):
            with self.assertRaisesRegex(MultiLeaseError, "worker_source_provenance"):
                claim_batch(
                    new_state(tasks=[task(0)]), expected_revision=0, workers=[worker],
                    approval_verifier=lambda *_: True, task_validator=lambda *_: True, now=NOW,
                )

    def test_expiry_receipt_preserves_source_run_provenance(self):
        worker = {
            "owner": "worker-0", "run_id": "run-0",
            "source_run_id": "700001", "source_run_attempt": 3,
            "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
            "source_repository": "nonkun12/line-bot",
        }
        state, leases = claim_batch(
            new_state(tasks=[task(0)]), expected_revision=0, workers=[worker],
            approval_verifier=lambda *_: True, task_validator=lambda *_: True,
            lease_seconds=30, now=NOW,
        )
        expired = expire_leases(state, expected_revision=state["revision"],
                                now=NOW + timedelta(seconds=31))
        receipt = expired["results"][0]
        self.assertEqual(receipt["source_run_id"], "700001")
        self.assertEqual(receipt["source_run_attempt"], 3)


    def test_unstarted_lease_release_requeues_without_consuming_attempt(self):
        from scripts.orca_multi_lease_queue import release_unstarted_lease
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        released = release_unstarted_lease(
            state, expected_revision=state["revision"], lease_id=leases[0]["lease_id"],
            owner="worker-0", run_id="run-0", base_sha=BASE,
            evidence_sha256=DIGEST, now=NOW,
        )
        self.assertEqual(released["tasks"][0]["status"], "queued")
        self.assertEqual(released["tasks"][0]["attempts"], 0)
        self.assertIsNone(released["tasks"][0]["active_lease_id"])
        self.assertEqual(released["leases"], {})
        self.assertEqual(released["results"][0]["status"], "not_started")
        self.assertEqual(released["results"][0]["attempt"], 1)
        validate_state(released)

    def test_unstarted_lease_release_rejects_attempt_mismatch(self):
        from scripts.orca_multi_lease_queue import release_unstarted_lease
        state, leases = claim(new_state(tasks=[task(0)]), n=1)
        state["tasks"][0]["attempts"] = 0
        with self.assertRaisesRegex(MultiLeaseError, "unstarted_attempt_binding_mismatch"):
            release_unstarted_lease(
                state, expected_revision=state["revision"], lease_id=leases[0]["lease_id"],
                owner="worker-0", run_id="run-0", base_sha=BASE,
                evidence_sha256=DIGEST, now=NOW,
            )

if __name__ == "__main__":
    unittest.main()


class RecoveryRetryAdmissionTests(unittest.TestCase):
    def _failed_state(self):
        row = task(91)
        row["allowed_paths"] = ["tests/"]
        state = new_state(tasks=[row])
        claimed, leases = claim_batch(
            state, expected_revision=0, workers=[{
                "owner": "worker-91", "run_id": "run-91",
                "source_run_id": "700091", "source_run_attempt": 1,
                "source_workflow": "worker.yml", "source_repository": "nonkun12/line-bot",
            }],
            approval_verifier=lambda _a, _t: True,
            task_validator=lambda _t: True, max_claims=1, now=NOW,
        )
        lease = leases[0]
        failed = fail_lease(
            claimed, expected_revision=claimed["revision"],
            lease_id=lease["lease_id"], owner=lease["owner"], run_id=lease["run_id"],
            base_sha=BASE, evidence_sha256=DIGEST, retryable=False, now=NOW,
        )
        return failed, failed["results"][-1]

    def _approval(self, receipt):
        return {
            "approval_id": "retry-approval-91", "nonce": "c" * 32,
            "action": "RETRY", "task_id": "task-91",
            "repository": "nonkun12/line-bot", "workflow": "worker.yml",
            "source_run_id": "700091", "source_run_attempt": 1,
            "failed_receipt_sha256": receipt["evidence_sha256"],
            "proposed_retry_attempt": 2, "base_sha": BASE,
            "allowed_paths": ["tests/"],
        }

    def test_signed_retry_is_consumed_once_and_only_requeues(self):
        from scripts.orca_multi_lease_queue import consume_recovery_retry_approval
        state, receipt = self._failed_state()
        approval = self._approval(receipt)
        updated = consume_recovery_retry_approval(
            state, expected_revision=state["revision"], approval=approval,
            failed_receipt=receipt, approval_verifier=lambda _a, _r: True,
            receipt_verifier=lambda _r: True, now=NOW,
        )
        self.assertEqual(updated["tasks"][0]["status"], "review_pending")
        with self.assertRaisesRegex(MultiLeaseError, "queue_empty"):
            claim_batch(
                updated, expected_revision=updated["revision"],
                workers=[{"owner": "retry-worker", "run_id": "retry-run"}],
                approval_verifier=lambda _a, _t: True,
                task_validator=lambda _t: True, max_claims=1, now=NOW,
            )
        self.assertIsNone(updated["tasks"][0]["active_lease_id"])
        self.assertEqual(updated["revision"], state["revision"] + 1)
        self.assertEqual(len(updated["consumed_retry_approvals"]), 1)
        self.assertFalse(updated["leases"])
        with self.assertRaisesRegex(MultiLeaseError, "retry_authorization_replayed"):
            consume_recovery_retry_approval(
                updated, expected_revision=updated["revision"], approval=approval,
                failed_receipt=receipt, approval_verifier=lambda _a, _r: True,
                receipt_verifier=lambda _r: True, now=NOW,
            )

    def test_retry_rejects_bad_signature_or_stale_receipt_without_mutation(self):
        from scripts.orca_multi_lease_queue import consume_recovery_retry_approval
        state, receipt = self._failed_state()
        approval = self._approval(receipt)
        with self.assertRaisesRegex(MultiLeaseError, "retry_approval_signature_rejected"):
            consume_recovery_retry_approval(
                state, expected_revision=state["revision"], approval=approval,
                failed_receipt=receipt, approval_verifier=lambda _a, _r: False,
                receipt_verifier=lambda _r: True, now=NOW,
            )
        self.assertEqual(state["tasks"][0]["status"], "failed")
        with self.assertRaisesRegex(MultiLeaseError, "retry_failed_receipt_digest_mismatch"):
            consume_recovery_retry_approval(
                state, expected_revision=state["revision"], approval={
                    **approval, "failed_receipt_sha256": "e" * 64,
                }, failed_receipt=receipt, approval_verifier=lambda _a, _r: True,
                receipt_verifier=lambda _r: True, now=NOW,
            )
        self.assertEqual(state["tasks"][0]["status"], "failed")

    def test_retry_respects_attempt_limit_and_global_hold(self):
        from scripts.orca_multi_lease_queue import consume_recovery_retry_approval
        state, receipt = self._failed_state()
        state["tasks"][0]["max_attempts"] = 1
        with self.assertRaisesRegex(MultiLeaseError, "retry_attempt_limit_reached"):
            consume_recovery_retry_approval(
                state, expected_revision=state["revision"], approval=self._approval(receipt),
                failed_receipt=receipt, approval_verifier=lambda _a, _r: True,
                receipt_verifier=lambda _r: True, now=NOW,
            )
        held, receipt = self._failed_state()
        held["global_hold"] = True
        with self.assertRaisesRegex(MultiLeaseError, "global_hold_active"):
            consume_recovery_retry_approval(
                held, expected_revision=held["revision"], approval=self._approval(receipt),
                failed_receipt=receipt, approval_verifier=lambda _a, _r: True,
                receipt_verifier=lambda _r: True, now=NOW,
            )
