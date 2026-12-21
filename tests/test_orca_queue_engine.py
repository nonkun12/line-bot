import unittest
from datetime import datetime, timezone, timedelta

from scripts.orca_queue_engine import (
    QueueTransitionError, claim, complete, enqueue, expire_lease, fail, mark_review_pending, quarantine, validate_state,
)


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


def empty_state(**overrides):
    state = {
        "schema_version": 1, "revision": 1, "global_hold": False,
        "emergency_stop": False, "emergency_stop_event": None,
        "tasks": [], "active_lease": None, "consumed_approval_ids": [],
    }
    state.update(overrides)
    return state


def admitted(state=None, *, approval_id="approval-1", task_id="task-1", max_attempts=2):
    task = {"task_id": task_id, "base_sha": BASE,
            "allowed_paths": ["tests/test_orca_queue_engine.py"],
            "instruction_sha256": "c" * 64, "max_attempts": max_attempts}
    approval = {"approval_id": approval_id, "task_id": task_id, "base_sha": BASE,
                "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z",
                "signature": "test-only"}
    return enqueue(state or empty_state(), task, approval,
                   approval_verifier=lambda _approval, _task: True, now=NOW)


class OrcaQueueEngineTests(unittest.TestCase):
    def test_enqueue_requires_verified_scoped_unexpired_approval(self):
        state = empty_state()
        task = {"task_id": "t", "base_sha": BASE, "allowed_paths": ["tests/test_x.py"],
                "instruction_sha256": "c" * 64}
        approval = {"approval_id": "a", "task_id": "t", "base_sha": BASE,
                    "allowed_paths": task["allowed_paths"],
                    "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z"}
        with self.assertRaisesRegex(QueueTransitionError, "approval_verification_failed"):
            enqueue(state, task, approval, approval_verifier=lambda *_: False, now=NOW)
        self.assertEqual(state["tasks"], [])

    def test_enqueue_rejects_non_test_scope_and_replay(self):
        state = empty_state()
        task = {"task_id": "t", "base_sha": BASE, "allowed_paths": ["scripts/run.py"],
                "instruction_sha256": "c" * 64}
        approval = {"approval_id": "a", "task_id": "t", "base_sha": BASE,
                    "allowed_paths": task["allowed_paths"],
                    "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z"}
        with self.assertRaisesRegex(QueueTransitionError, "test_scope_only"):
            enqueue(state, task, approval, approval_verifier=lambda *_: True, now=NOW)
        task["allowed_paths"] = ["tests/test_x.py"]
        approval["allowed_paths"] = task["allowed_paths"]
        once = enqueue(state, task, approval, approval_verifier=lambda *_: True, now=NOW)
        with self.assertRaisesRegex(QueueTransitionError, "approval_replay_rejected"):
            enqueue(once, {**task, "task_id": "t2"}, {**approval, "task_id": "t2"},
                    approval_verifier=lambda *_: True, now=NOW)

    def test_global_hold_and_emergency_stop_block_admission_and_claim(self):
        for flags, reason in [({"global_hold": True}, "global_hold_active"),
                              ({"emergency_stop": True}, "emergency_stop_active")]:
            with self.assertRaisesRegex(QueueTransitionError, reason):
                admitted(empty_state(**flags))
        queued = admitted()
        blocked = {**queued, "emergency_stop": True}
        with self.assertRaisesRegex(QueueTransitionError, "emergency_stop_active"):
            claim(blocked, owner="worker", run_id="run-1", approval_verifier=lambda *_: True, now=NOW)

    def test_claim_is_exclusive_and_complete_requires_matching_lease(self):
        queued = admitted()
        claimed, task = claim(queued, owner="worker", run_id="run-1", approval_verifier=lambda *_: True, now=NOW)
        self.assertEqual(task["attempts"], 1)
        with self.assertRaisesRegex(QueueTransitionError, "active_lease_exists"):
            claim(claimed, owner="other", run_id="run-2", now=NOW)
        lease_id = claimed["active_lease"]["lease_id"]
        wrong_owner_evidence = {
            "schema_version": 1, "status": "VERIFIED", "envelope_sha256": "a" * 64,
            "task_id": "task-1", "base_sha": claimed["tasks"][0]["base_sha"],
            "lease_id": lease_id, "owner": "other", "run_id": "run-1",
        }
        with self.assertRaisesRegex(QueueTransitionError, "lease_owner_mismatch"):
            complete(claimed, task_id="task-1", owner="other", run_id="run-1",
                     completion_evidence=wrong_owner_evidence, now=NOW)
        evidence = {**wrong_owner_evidence, "owner": "worker"}
        done = complete(claimed, task_id="task-1", owner="worker", run_id="run-1",
                        completion_evidence=evidence, now=NOW)
        self.assertEqual(done["tasks"][0]["status"], "done")
        self.assertIsNone(done["active_lease"])

    def test_completion_evidence_requires_exact_schema_and_hex_identities(self):
        queued = admitted()
        claimed, _ = claim(queued, owner="worker", run_id="run-1",
                           approval_verifier=lambda *_: True, now=NOW)
        lease_id = claimed["active_lease"]["lease_id"]
        valid = {
            "schema_version": 1, "status": "VERIFIED", "envelope_sha256": "d" * 64,
            "task_id": "task-1", "base_sha": BASE, "lease_id": lease_id,
            "owner": "worker", "run_id": "run-1",
        }
        invalid_variants = [
            {**valid, "base_sha": "g" + BASE[1:]},
            {**valid, "lease_id": "z" + lease_id[1:]},
            {**valid, "envelope_sha256": "z" + ("d" * 63)},
            {**valid, "unexpected": "must-not-be-accepted"},
        ]
        for evidence in invalid_variants:
            with self.subTest(evidence=evidence):
                with self.assertRaisesRegex(QueueTransitionError, "completion_attestation_evidence_invalid"):
                    complete(claimed, task_id="task-1", owner="worker", run_id="run-1",
                             completion_evidence=evidence, now=NOW)
        self.assertEqual(claimed["tasks"][0]["status"], "claimed")
        self.assertEqual(claimed["active_lease"]["lease_id"], lease_id)

    def test_retry_is_bounded_and_nonretryable_failure_is_terminal(self):
        queued = admitted(max_attempts=2)
        first, _ = claim(queued, owner="worker", run_id="run-1", approval_verifier=lambda *_: True, now=NOW)
        retried = fail(first, task_id="task-1", owner="worker", run_id="run-1", retryable=True, now=NOW)
        self.assertEqual(retried["tasks"][0]["status"], "queued")
        second, _ = claim(retried, owner="worker", run_id="run-2", approval_verifier=lambda *_: True, now=NOW)
        terminal = fail(second, task_id="task-1", owner="worker", run_id="run-2", retryable=True, now=NOW)
        self.assertEqual(terminal["tasks"][0]["status"], "failed")

    def test_global_hold_during_claimed_task_prevents_retry(self):
        claimed, _ = claim(admitted(), owner="worker", run_id="run-1", approval_verifier=lambda *_: True, now=NOW)
        held = {**claimed, "global_hold": True}
        terminal = fail(held, task_id="task-1", owner="worker", run_id="run-1", retryable=True, now=NOW)
        self.assertEqual(terminal["tasks"][0]["status"], "failed")

    def test_expired_lease_is_quarantined_and_not_reclaimed(self):
        claimed, _ = claim(admitted(), owner="worker", run_id="run-1", lease_seconds=30, approval_verifier=lambda *_: True, now=NOW)
        with self.assertRaisesRegex(QueueTransitionError, "lease_not_expired"):
            expire_lease(claimed, now=NOW + timedelta(seconds=29))
        frozen = expire_lease(claimed, now=NOW + timedelta(seconds=31))
        self.assertEqual(frozen["tasks"][0]["status"], "quarantined")
        self.assertEqual(frozen["tasks"][0]["quarantine_reason"], "lease_expired_unresolved")
        self.assertEqual(frozen["active_lease"], claimed["active_lease"])
        with self.assertRaisesRegex(QueueTransitionError, "quarantined_lease_requires_manual_recovery"):
            claim(frozen, owner="worker-2", run_id="run-2", approval_verifier=lambda *_: True,
                  now=NOW + timedelta(seconds=32))

    def test_claim_never_reclaims_expired_lease_inline(self):
        first, _ = claim(
            admitted(max_attempts=2), owner="worker-1", run_id="run-1",
            lease_seconds=30, approval_verifier=lambda *_: True, now=NOW,
        )
        with self.assertRaisesRegex(QueueTransitionError, "quarantined_lease_requires_manual_recovery"):
            claim(first, owner="worker-2", run_id="run-2",
                  approval_verifier=lambda *_: True, now=NOW + timedelta(seconds=31))
        self.assertEqual(first["tasks"][0]["status"], "claimed")
        self.assertEqual(first["active_lease"]["owner"], "worker-1")

    def test_claim_preflight_rejection_does_not_consume_attempt_or_lease(self):
        queued = admitted()
        with self.assertRaisesRegex(QueueTransitionError, "claim_task_preflight_rejected"):
            claim(queued, owner="worker", run_id="run-1",
                  task_validator=lambda _candidate: False, now=NOW)
        self.assertEqual(queued["tasks"][0]["attempts"], 0)
        self.assertEqual(queued["tasks"][0]["status"], "queued")
        self.assertIsNone(queued["active_lease"])

    def test_state_validation_rejects_two_claimed_or_invalid_revision(self):
        invalid = empty_state(tasks=[
            {"task_id": "a", "status": "claimed", "attempts": 1, "max_attempts": 2,
             "approval_id": "approval-a", "approval": {"approval_id": "approval-a"}, "instruction_sha256": "c" * 64},
            {"task_id": "b", "status": "claimed", "attempts": 1, "max_attempts": 2,
             "approval_id": "approval-b", "approval": {"approval_id": "approval-b"}, "instruction_sha256": "c" * 64},
        ], active_lease={"task_id": "a", "owner": "w", "run_id": "r",
                         "expires_at": "2026-12-08T13:00:00Z"})
        with self.assertRaisesRegex(QueueTransitionError, "active_lease_mismatch"):
            validate_state(invalid)
        with self.assertRaisesRegex(QueueTransitionError, "queue_revision_invalid"):
            validate_state(empty_state(revision=True))


    def _review_evidence(self):
        return {
            "produced_sha": "b" * 40,
            "run_nonce": "d" * 32,
            "source_run_id": 12345,
            "source_run_attempt": 2,
            "verification_run_id": 67890,
            "verification_run_attempt": 1,
            "candidate_branch": "rea-candidate/12345",
            "candidate_evidence_sha256": "e" * 64,
            "receipt_sha256": "f" * 64,
        }

    def test_verified_pending_review_releases_lease_without_completing_task(self):
        claimed, _ = claim(
            admitted(), owner="worker", run_id="run-1",
            approval_verifier=lambda *_: True, now=NOW,
        )
        pending = mark_review_pending(
            claimed, task_id="task-1", owner="worker", run_id="run-1",
            evidence=self._review_evidence(), now=NOW,
        )
        task = pending["tasks"][0]
        self.assertEqual(task["status"], "review_pending")
        self.assertEqual(task["review_evidence"]["status"], "VERIFIED_PENDING_REVIEW")
        self.assertRegex(task["review_evidence"]["lease_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(task["review_evidence"]["lease_owner"], "worker")
        self.assertEqual(task["review_evidence"]["lease_run_id"], "run-1")
        self.assertTrue(task["review_evidence"]["human_review_required"])
        self.assertFalse(task["review_evidence"]["completion_authorized"])
        self.assertIsNone(pending["active_lease"])
        review_lease_id = claimed["active_lease"]["lease_id"]
        evidence = {
            "schema_version": 1, "status": "VERIFIED", "envelope_sha256": "a" * 64,
            "task_id": "task-1", "base_sha": claimed["tasks"][0]["base_sha"],
            "lease_id": review_lease_id, "owner": "worker", "run_id": "run-1",
        }
        with self.assertRaisesRegex(QueueTransitionError, "lease_owner_mismatch"):
            complete(pending, task_id="task-1", owner="worker", run_id="run-1",
                     completion_evidence=evidence, now=NOW)
        self.assertEqual(pending["tasks"][0]["status"], "review_pending")

    def test_review_pending_requires_exact_unexpired_lease(self):
        claimed, _ = claim(
            admitted(), owner="worker", run_id="run-1",
            approval_verifier=lambda *_: True, now=NOW,
        )
        with self.assertRaisesRegex(QueueTransitionError, "lease_owner_mismatch"):
            mark_review_pending(
                claimed, task_id="task-1", owner="other", run_id="run-1",
                evidence=self._review_evidence(), now=NOW,
            )
        with self.assertRaisesRegex(QueueTransitionError, "lease_expired"):
            mark_review_pending(
                claimed, task_id="task-1", owner="worker", run_id="run-1",
                evidence=self._review_evidence(), now=NOW + timedelta(seconds=2700),
            )

    def test_review_pending_rejects_missing_or_mismatched_evidence(self):
        claimed, _ = claim(
            admitted(), owner="worker", run_id="run-1",
            approval_verifier=lambda *_: True, now=NOW,
        )
        for change in (
            {"source_run_attempt": None},
            {"verification_run_id": 0},
            {"candidate_branch": "rea-candidate/99999"},
            {"receipt_sha256": "not-a-digest"},
        ):
            evidence = self._review_evidence()
            evidence.update(change)
            with self.subTest(change=change):
                with self.assertRaisesRegex(QueueTransitionError, "review_pending_evidence_invalid"):
                    mark_review_pending(
                        claimed, task_id="task-1", owner="worker", run_id="run-1",
                        evidence=evidence, now=NOW,
                    )

    def test_state_validation_rejects_review_pending_without_bound_evidence(self):
        queued = admitted()
        queued["tasks"][0]["status"] = "review_pending"
        with self.assertRaisesRegex(QueueTransitionError, "review_pending_evidence_missing"):
            validate_state(queued)


    def test_quarantine_retains_lease_and_cannot_be_reclaimed_after_expiry(self):
        claimed, _ = claim(
            admitted(max_attempts=3), owner="worker", run_id="run-1",
            lease_seconds=30, approval_verifier=lambda *_: True, now=NOW,
        )
        frozen = quarantine(
            claimed, task_id="task-1", owner="worker", run_id="run-1",
            reason="completion_attestation_not_verified", now=NOW,
        )
        self.assertEqual(frozen["tasks"][0]["status"], "quarantined")
        self.assertEqual(frozen["tasks"][0]["quarantine_reason"], "completion_attestation_not_verified")
        self.assertEqual(frozen["active_lease"]["lease_id"], claimed["active_lease"]["lease_id"])
        with self.assertRaisesRegex(QueueTransitionError, "quarantined_lease_requires_manual_recovery"):
            expire_lease(frozen, now=NOW + timedelta(seconds=31))
        with self.assertRaisesRegex(QueueTransitionError, "quarantined_lease_requires_manual_recovery"):
            claim(
                frozen, owner="worker-2", run_id="run-2",
                approval_verifier=lambda *_: True, now=NOW + timedelta(seconds=31),
            )
        self.assertEqual(frozen["tasks"][0]["status"], "quarantined")
        self.assertEqual(frozen["active_lease"]["owner"], "worker")

    def test_attestation_failure_can_quarantine_after_lease_expiry(self):
        claimed, _ = claim(
            admitted(max_attempts=3), owner="worker", run_id="run-1",
            lease_seconds=30, approval_verifier=lambda *_: True, now=NOW,
        )
        frozen = quarantine(
            claimed, task_id="task-1", owner="worker", run_id="run-1",
            reason="completion_attestation_not_verified", now=NOW + timedelta(seconds=31),
        )
        self.assertEqual(frozen["tasks"][0]["status"], "quarantined")
        self.assertEqual(frozen["tasks"][0]["quarantine_reason"], "completion_attestation_not_verified")
        self.assertEqual(frozen["active_lease"], claimed["active_lease"])

if __name__ == "__main__":
    unittest.main()
