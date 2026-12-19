import unittest
from datetime import datetime, timezone, timedelta

from scripts.orca_queue_engine import (
    QueueTransitionError, claim, complete, enqueue, expire_lease, fail, mark_review_pending, validate_state,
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
        with self.assertRaisesRegex(QueueTransitionError, "lease_owner_mismatch"):
            complete(claimed, task_id="task-1", owner="other", run_id="run-1", now=NOW)
        done = complete(claimed, task_id="task-1", owner="worker", run_id="run-1", now=NOW)
        self.assertEqual(done["tasks"][0]["status"], "done")
        self.assertIsNone(done["active_lease"])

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

    def test_expired_lease_can_be_reclaimed_only_with_remaining_attempts(self):
        claimed, _ = claim(admitted(), owner="worker", run_id="run-1", lease_seconds=30, approval_verifier=lambda *_: True, now=NOW)
        with self.assertRaisesRegex(QueueTransitionError, "lease_not_expired"):
            expire_lease(claimed, now=NOW + timedelta(seconds=29))
        recovered = expire_lease(claimed, now=NOW + timedelta(seconds=31))
        self.assertEqual(recovered["tasks"][0]["status"], "queued")
        self.assertIsNone(recovered["active_lease"])

    def test_claim_recovers_expired_lease_and_preflights_before_new_claim(self):
        queued = admitted(max_attempts=2)
        first, _ = claim(queued, owner="worker-1", run_id="run-1",
                         lease_seconds=30, approval_verifier=lambda *_: True, now=NOW)
        calls = []
        recovered, task = claim(
            first, owner="worker-2", run_id="run-2",
            approval_verifier=lambda *_: True,
            task_validator=lambda candidate: calls.append(candidate["task_id"]) or True,
            now=NOW + timedelta(seconds=31),
        )
        self.assertEqual(calls, ["task-1"])
        self.assertEqual(task["attempts"], 2)
        self.assertEqual(recovered["tasks"][0]["status"], "claimed")
        self.assertEqual(recovered["active_lease"]["owner"], "worker-2")
        self.assertEqual(recovered["revision"], first["revision"] + 1)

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
        with self.assertRaisesRegex(QueueTransitionError, "lease_owner_mismatch"):
            complete(pending, task_id="task-1", owner="worker", run_id="run-1", now=NOW)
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



    def _completion_attestation(self, pending):
        task = pending["tasks"][0]
        evidence = task["review_evidence"]
        return {
            "task_id": task["task_id"], "logical_task_id": task.get("logical_task_id", task["task_id"]),
            "source_sha": task["base_sha"], "produced_sha": evidence["produced_sha"],
            "run_nonce": evidence["run_nonce"], "lease_id": evidence["lease_id"],
            "lease_owner": evidence["lease_owner"], "lease_run_id": evidence["lease_run_id"],
            "source_run_id": evidence["source_run_id"], "source_run_attempt": evidence["source_run_attempt"],
            "verification_run_id": evidence["verification_run_id"],
            "verification_run_attempt": evidence["verification_run_attempt"],
            "candidate_evidence_sha256": evidence["candidate_evidence_sha256"],
            "receipt_sha256": evidence["receipt_sha256"], "envelope_sha256": "9" * 64,
        }

    def _pending_for_completion(self):
        claimed, _ = claim(admitted(), owner="worker", run_id="run-1",
                           approval_verifier=lambda *_: True, now=NOW)
        return mark_review_pending(claimed, task_id="task-1", owner="worker", run_id="run-1",
                                   evidence=self._review_evidence(), now=NOW)

    def test_review_pending_completion_requires_verified_attestation_and_consumes_nonce(self):
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        calls = []
        done = complete_review_pending(
            pending, task_id="task-1", attestation=proof,
            completion_attestation_verifier=lambda p, e: calls.append((p, e)) or True,
            now=NOW + timedelta(minutes=1),
        )
        self.assertEqual(done["tasks"][0]["status"], "done")
        self.assertEqual(done["consumed_completion_nonces"], ["d" * 32])
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(QueueTransitionError, "task_not_review_pending"):
            complete_review_pending(done, task_id="task-1", attestation=proof,
                                    completion_attestation_verifier=lambda *_: True,
                                    now=NOW + timedelta(minutes=1))

    def test_review_pending_completion_rejects_binding_mismatch_verifier_failure_and_replay(self):
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        for key, value in (("lease_id", "0" * 64), ("produced_sha", "1" * 40),
                           ("source_sha", "2" * 40), ("run_nonce", "3" * 32)):
            altered = dict(proof)
            altered[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(
                QueueTransitionError, "completion_attestation_binding_mismatch"
            ):
                complete_review_pending(pending, task_id="task-1", attestation=altered,
                                        completion_attestation_verifier=lambda *_: True,
                                        now=NOW + timedelta(minutes=1))
        with self.assertRaisesRegex(QueueTransitionError, "completion_attestation_verification_failed"):
            complete_review_pending(pending, task_id="task-1", attestation=proof,
                                    completion_attestation_verifier=lambda *_: False,
                                    now=NOW + timedelta(minutes=1))
        replay = {**pending, "consumed_completion_nonces": ["d" * 32]}
        with self.assertRaisesRegex(QueueTransitionError, "completion_nonce_replay_rejected"):
            complete_review_pending(replay, task_id="task-1", attestation=proof,
                                    completion_attestation_verifier=lambda *_: True,
                                    now=NOW + timedelta(minutes=1))


    def test_review_pending_completion_explicitly_rejects_replayed_nonce(self):
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        done = complete_review_pending(
            pending, task_id="task-1", attestation=proof,
            completion_attestation_verifier=lambda *_: True,
            now=NOW + timedelta(minutes=1),
        )
        self.assertEqual(done["consumed_completion_nonces"], ["d" * 32])
        with self.assertRaisesRegex(QueueTransitionError, "task_not_review_pending"):
            complete_review_pending(
                done, task_id="task-1", attestation=proof,
                completion_attestation_verifier=lambda *_: True,
                now=NOW + timedelta(minutes=2),
            )
        # Also exercise the nonce guard for a still-pending snapshot carrying
        # a previously persisted replay marker (defense in depth).
        replay_snapshot = {**pending, "consumed_completion_nonces": ["d" * 32]}
        with self.assertRaisesRegex(QueueTransitionError, "completion_nonce_replay_rejected"):
            complete_review_pending(
                replay_snapshot, task_id="task-1", attestation=proof,
                completion_attestation_verifier=lambda *_: True,
                now=NOW + timedelta(minutes=2),
            )


    def test_review_pending_completion_blocks_holds_and_expired_lease(self):
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        for state, now, reason in (
            ({**pending, "global_hold": True}, NOW + timedelta(minutes=1), "global_hold_active"),
            ({**pending, "emergency_stop": True}, NOW + timedelta(minutes=1), "emergency_stop_active"),
            (pending, NOW + timedelta(hours=1), "review_pending_lease_expired"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(QueueTransitionError, reason):
                complete_review_pending(state, task_id="task-1", attestation=proof,
                                        completion_attestation_verifier=lambda *_: True, now=now)


    def test_review_pending_completion_rejects_each_required_binding_substitution(self):
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        substitutions = {
            "task_id": "other-task", "logical_task_id": "other-logical",
            "source_sha": "2" * 40, "produced_sha": "1" * 40,
            "run_nonce": "3" * 32, "lease_id": "0" * 64,
            "lease_owner": "other-owner", "lease_run_id": "other-run",
            "source_run_id": 999, "source_run_attempt": 3,
            "verification_run_id": 998, "verification_run_attempt": 2,
            "candidate_evidence_sha256": "4" * 64, "receipt_sha256": "5" * 64,
        }
        for key, value in substitutions.items():
            altered = dict(proof)
            altered[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(
                QueueTransitionError, "completion_attestation_binding_mismatch"
            ):
                complete_review_pending(
                    pending, task_id="task-1", attestation=altered,
                    completion_attestation_verifier=lambda *_: True,
                    now=NOW + timedelta(minutes=1),
                )

    def test_done_review_pending_state_requires_valid_completion_receipt(self):
        import copy
        from scripts.orca_queue_engine import complete_review_pending
        pending = self._pending_for_completion()
        proof = self._completion_attestation(pending)
        done = complete_review_pending(
            pending, task_id="task-1", attestation=proof,
            completion_attestation_verifier=lambda *_: True,
            now=NOW + timedelta(minutes=1),
        )
        tampered = copy.deepcopy(done)
        tampered["tasks"][0]["completion_attestation_sha256"] = "bad"
        with self.assertRaisesRegex(QueueTransitionError, "done_completion_attestation_digest_invalid"):
            validate_state(tampered)
        tampered = copy.deepcopy(done)
        tampered["tasks"][0]["completed_at"] = "not-a-time"
        with self.assertRaisesRegex(QueueTransitionError, "completed_at_invalid"):
            validate_state(tampered)

if __name__ == "__main__":
    unittest.main()
