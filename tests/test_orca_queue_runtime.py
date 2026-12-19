from datetime import datetime, timezone

from scripts.orca_queue_runtime import OrcaQueueRuntime


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


class MemoryStore:
    def __init__(self):
        self.sha = "a" * 40
        self.state = {
            "schema_version": 1, "revision": 1, "global_hold": False,
            "emergency_stop": False, "emergency_stop_event": None,
            "tasks": [], "active_lease": None, "consumed_approval_ids": [],
        }
    def load(self):
        return self.sha, self.state
    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.sha
        self.state = new_state
        self.sha = chr(ord(self.sha[0]) + 1) * 40
        return self.sha


def test_runtime_connects_verified_admission_claim_and_completion_to_store():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {
        "task_id": "task-1", "base_sha": "b" * 40,
        "allowed_paths": ["tests/test_orca_queue_engine.py"],
        "instruction_sha256": "c" * 64,
    }
    approval = {
        "approval_id": "approval-1", "task_id": "task-1",
        "base_sha": "b" * 40, "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["consumed_approval_ids"] == ["approval-1"]

    _, claimed = runtime.claim(owner="worker", run_id="run-1", now=NOW)
    assert claimed["task_id"] == "task-1"
    assert store.state["active_lease"]["owner"] == "worker"

    runtime.complete(task_id="task-1", owner="worker", run_id="run-1", now=NOW)
    assert store.state["tasks"][0]["status"] == "done"
    assert store.state["active_lease"] is None


def test_runtime_fails_closed_when_store_revision_conflicts():
    class ConflictingStore(MemoryStore):
        def commit(self, *, expected_ref_sha, new_state):
            raise RuntimeError("queue_state_ref_conflict")
    runtime = OrcaQueueRuntime(store=ConflictingStore(), approval_verifier=lambda *_: True)
    task = {"task_id": "t", "base_sha": "b" * 40, "allowed_paths": ["tests/test_x.py"],
            "instruction_sha256": "c" * 64}
    approval = {"approval_id": "a", "task_id": "t", "base_sha": "b" * 40,
                "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z"}
    try:
        runtime.admit(task, approval, now=NOW)
    except RuntimeError as exc:
        assert "conflict" in str(exc)
    else:
        raise AssertionError("CAS conflict must stop admission")


def test_runtime_rejects_tampered_signed_approval_at_claim_time():
    import base64
    from datetime import timedelta

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.orca_approval_verifier import build_ed25519_verifier, canonical_payload

    now = datetime.now(timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    keys = {"claim-test": base64.b64encode(public_key).decode("ascii")}
    task = {
        "task_id": "signed-task",
        "base_sha": "b" * 40,
        "allowed_paths": ["tests/test_orca_queue_engine.py"],
        "instruction_sha256": "c" * 64,
    }
    approval = {
        "schema_version": 1,
        "approval_id": "signed-approval",
        "task_id": task["task_id"],
        "base_sha": task["base_sha"],
        "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"],
        "issued_at": (now - timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
        "key_id": "claim-test",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload({**approval, "signature": ""}))
    ).decode("ascii")

    store = MemoryStore()
    runtime = OrcaQueueRuntime(
        store=store,
        approval_verifier=build_ed25519_verifier(keys, clock=lambda: now),
    )
    runtime.admit(task, approval, now=now)
    stored = store.state["tasks"][0]["approval"]
    stored["signature"] = base64.b64encode(b"x" * 64).decode("ascii")

    try:
        runtime.claim(owner="worker", run_id="run-tampered", now=now)
    except ValueError as exc:
        assert "claim_approval_verification_failed" in str(exc)
    else:
        raise AssertionError("claim must reject a tampered persisted signature")

    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["active_lease"] is None

def test_runtime_claim_recovers_expired_lease_before_reclaim():
    from datetime import timedelta
    from scripts.orca_queue_engine import enqueue, claim

    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {"task_id": "lease-task", "base_sha": "b" * 40,
            "allowed_paths": ["tests/test_orca_queue_engine.py"],
            "instruction_sha256": "c" * 64}
    approval = {"approval_id": "lease-approval", "task_id": "lease-task",
                "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"],
                "expires_at": "2026-12-08T13:00:00Z"}
    runtime.admit(task, approval, now=NOW)
    runtime.claim(owner="stalled-worker", run_id="run-old", lease_seconds=30, now=NOW)
    previous_revision = store.state["revision"]
    _, reclaimed = runtime.claim(owner="worker-2", run_id="run-new",
                                 now=NOW + timedelta(seconds=31))
    assert reclaimed["task_id"] == "lease-task"
    assert reclaimed["attempts"] == 2
    assert store.state["active_lease"]["owner"] == "worker-2"
    assert store.state["revision"] == previous_revision + 2


def test_runtime_persists_expired_terminal_lease_when_queue_is_empty():
    from datetime import timedelta

    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {"task_id": "terminal-lease", "base_sha": "b" * 40,
            "allowed_paths": ["tests/test_orca_queue_engine.py"],
            "instruction_sha256": "c" * 64, "max_attempts": 1}
    approval = {"approval_id": "terminal-approval", "task_id": "terminal-lease",
                "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"],
                "expires_at": "2026-12-08T13:00:00Z"}
    runtime.admit(task, approval, now=NOW)
    runtime.claim(owner="stalled-worker", run_id="run-old", lease_seconds=30, now=NOW)
    previous_revision = store.state["revision"]

    try:
        runtime.claim(owner="worker-2", run_id="run-new", now=NOW + timedelta(seconds=31))
    except ValueError as exc:
        assert "queue_empty" in str(exc)
    else:
        raise AssertionError("terminal expired task must not be reclaimed")

    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None
    assert store.state["revision"] == previous_revision + 1


def test_runtime_persists_verified_pending_review_with_same_lease_identity():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {
        "task_id": "review-task", "base_sha": "b" * 40,
        "allowed_paths": ["tests/test_orca_queue_engine.py"],
        "instruction_sha256": "c" * 64,
    }
    approval = {
        "approval_id": "review-approval", "task_id": "review-task",
        "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"],
        "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    runtime.claim(owner="worker", run_id="source-run-123", now=NOW)
    lease_id = store.state["active_lease"]["lease_id"]
    revision_before = store.state["revision"]

    evidence = {
        "produced_sha": "d" * 40,
        "run_nonce": "e" * 32,
        "source_run_id": 123,
        "source_run_attempt": 1,
        "verification_run_id": 456,
        "verification_run_attempt": 1,
        "candidate_branch": "rea-candidate/123",
        "candidate_evidence_sha256": "f" * 64,
        "receipt_sha256": "a" * 64,
    }
    runtime.mark_review_pending(
        task_id="review-task", owner="worker", run_id="source-run-123",
        evidence=evidence, now=NOW,
    )

    persisted = store.state["tasks"][0]
    assert persisted["status"] == "review_pending"
    assert persisted["review_evidence"]["lease_id"] == lease_id
    assert persisted["review_evidence"]["lease_owner"] == "worker"
    assert persisted["review_evidence"]["lease_run_id"] == "source-run-123"
    assert persisted["review_evidence"]["completion_authorized"] is False
    assert store.state["active_lease"] is None
    assert store.state["revision"] == revision_before + 1


def test_runtime_completes_review_pending_with_attestation_and_single_cas_commit():
    store = MemoryStore()
    calls = []
    runtime = OrcaQueueRuntime(
        store=store,
        approval_verifier=lambda *_: True,
        completion_attestation_verifier=lambda proof, expected: calls.append((proof, expected)) or True,
    )
    task = {
        "task_id": "review-complete-task", "logical_task_id": "logical-1",
        "base_sha": "b" * 40, "allowed_paths": ["tests/test_orca_queue_engine.py"],
        "instruction_sha256": "c" * 64,
    }
    approval = {
        "approval_id": "review-complete-approval", "task_id": task["task_id"],
        "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    runtime.claim(owner="worker", run_id="source-run-1", now=NOW)
    evidence = {
        "produced_sha": "d" * 40, "run_nonce": "e" * 32,
        "source_run_id": 123, "source_run_attempt": 1,
        "verification_run_id": 456, "verification_run_attempt": 1,
        "candidate_branch": "rea-candidate/123",
        "candidate_evidence_sha256": "f" * 64, "receipt_sha256": "a" * 64,
    }
    runtime.mark_review_pending(
        task_id=task["task_id"], owner="worker", run_id="source-run-1",
        evidence=evidence, now=NOW,
    )
    pending = store.state["tasks"][0]["review_evidence"]
    proof = {
        "task_id": task["task_id"], "logical_task_id": task["logical_task_id"],
        "source_sha": task["base_sha"], "produced_sha": evidence["produced_sha"],
        "run_nonce": evidence["run_nonce"], "lease_id": pending["lease_id"],
        "lease_owner": pending["lease_owner"], "lease_run_id": pending["lease_run_id"],
        "source_run_id": evidence["source_run_id"], "source_run_attempt": 1,
        "verification_run_id": evidence["verification_run_id"], "verification_run_attempt": 1,
        "candidate_evidence_sha256": evidence["candidate_evidence_sha256"],
        "receipt_sha256": evidence["receipt_sha256"], "envelope_sha256": "9" * 64,
    }
    revision_before = store.state["revision"]
    runtime.complete_review_pending(
        task_id=task["task_id"], attestation=proof, now=NOW,
    )
    assert store.state["tasks"][0]["status"] == "done"
    assert store.state["consumed_completion_nonces"] == [evidence["run_nonce"]]
    assert store.state["revision"] == revision_before + 1
    assert len(calls) == 1


def test_runtime_review_pending_completion_requires_verifier_and_preserves_state_on_cas_conflict():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    try:
        runtime.complete_review_pending(task_id="missing", attestation={})
    except ValueError as exc:
        assert "completion_attestation_verifier_required" in str(exc)
    else:
        raise AssertionError("completion must fail closed without verifier")
    assert store.state["revision"] == 1


def test_runtime_completion_cas_conflict_does_not_persist_nonce_or_done_state():
    from datetime import timedelta

    class ConflictStore(MemoryStore):
        def commit(self, *, expected_ref_sha, new_state):
            raise RuntimeError("queue_state_ref_conflict")

    store = MemoryStore()
    setup = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {"task_id":"cas-task","base_sha":"b"*40,
            "allowed_paths":["tests/test_orca_queue_engine.py"],
            "instruction_sha256":"c"*64}
    approval = {"approval_id":"cas-approval","task_id":"cas-task","base_sha":"b"*40,
                "allowed_paths":task["allowed_paths"],"instruction_sha256":"c"*64,
                "expires_at":"2026-12-08T13:00:00Z"}
    setup.admit(task, approval, now=NOW)
    setup.claim(owner="worker", run_id="source-run", now=NOW)
    evidence = {"produced_sha":"d"*40,"run_nonce":"e"*32,"source_run_id":123,
                "source_run_attempt":1,"verification_run_id":456,
                "verification_run_attempt":1,"candidate_branch":"rea-candidate/123",
                "candidate_evidence_sha256":"f"*64,"receipt_sha256":"a"*64}
    setup.mark_review_pending(task_id="cas-task", owner="worker", run_id="source-run",
                              evidence=evidence, now=NOW)
    pending = store.state["tasks"][0]
    ev = pending["review_evidence"]
    proof = {"task_id":"cas-task","logical_task_id":"cas-task","source_sha":"b"*40,
             "produced_sha":"d"*40,"run_nonce":"e"*32,"lease_id":ev["lease_id"],
             "lease_owner":"worker","lease_run_id":"source-run","source_run_id":123,
             "source_run_attempt":1,"verification_run_id":456,"verification_run_attempt":1,
             "candidate_evidence_sha256":"f"*64,"receipt_sha256":"a"*64,
             "envelope_sha256":"9"*64}
    conflict = ConflictStore()
    conflict.sha = store.sha
    conflict.state = store.state
    runtime = OrcaQueueRuntime(store=conflict, approval_verifier=lambda *_: True,
                               completion_attestation_verifier=lambda *_: True)
    try:
        runtime.complete_review_pending(task_id="cas-task", attestation=proof,
                                        now=NOW + timedelta(minutes=1))
    except RuntimeError as exc:
        assert "queue_state_ref_conflict" in str(exc)
    else:
        raise AssertionError("CAS conflict must propagate")
    assert conflict.state["tasks"][0]["status"] == "review_pending"
    assert conflict.state.get("consumed_completion_nonces", []) == []



def test_runtime_parallel_completion_allows_only_one_cas_winner():
    from copy import deepcopy
    from datetime import timedelta

    backing = MemoryStore()
    setup = OrcaQueueRuntime(store=backing, approval_verifier=lambda *_: True)
    task = {"task_id": "parallel-task", "base_sha": "b" * 40,
            "allowed_paths": ["tests/test_orca_queue_engine.py"],
            "instruction_sha256": "c" * 64}
    approval = {"approval_id": "parallel-approval", "task_id": "parallel-task",
                "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"],
                "expires_at": "2026-12-08T13:00:00Z"}
    setup.admit(task, approval, now=NOW)
    setup.claim(owner="worker", run_id="source-run", now=NOW)
    evidence = {"produced_sha": "d" * 40, "run_nonce": "e" * 32,
                "source_run_id": 123, "source_run_attempt": 1,
                "verification_run_id": 456, "verification_run_attempt": 1,
                "candidate_branch": "rea-candidate/123",
                "candidate_evidence_sha256": "f" * 64, "receipt_sha256": "a" * 64}
    setup.mark_review_pending(task_id="parallel-task", owner="worker",
                              run_id="source-run", evidence=evidence, now=NOW)
    ev = backing.state["tasks"][0]["review_evidence"]
    proof = {"task_id": "parallel-task", "logical_task_id": "parallel-task",
             "source_sha": "b" * 40, "produced_sha": "d" * 40,
             "run_nonce": "e" * 32, "lease_id": ev["lease_id"],
             "lease_owner": "worker", "lease_run_id": "source-run",
             "source_run_id": 123, "source_run_attempt": 1,
             "verification_run_id": 456, "verification_run_attempt": 1,
             "candidate_evidence_sha256": "f" * 64, "receipt_sha256": "a" * 64,
             "envelope_sha256": "9" * 64}

    class StaleSnapshotStore:
        def __init__(self, delegate):
            self.delegate = delegate
            self.ref, self.snapshot = delegate.load()
            self.snapshot = deepcopy(self.snapshot)
        def load(self):
            return self.ref, deepcopy(self.snapshot)
        def commit(self, *, expected_ref_sha, new_state):
            return self.delegate.commit(expected_ref_sha=expected_ref_sha, new_state=new_state)

    # Worker A loads the same revision first and pauses before commit.
    stale_store = StaleSnapshotStore(backing)
    worker_a = OrcaQueueRuntime(
        store=stale_store, approval_verifier=lambda *_: True,
        completion_attestation_verifier=lambda *_: True)
    # Worker B commits the completion from that same starting revision.
    worker_b = OrcaQueueRuntime(
        store=backing, approval_verifier=lambda *_: True,
        completion_attestation_verifier=lambda *_: True)
    worker_b.complete_review_pending(task_id="parallel-task", attestation=proof,
                                     now=NOW + timedelta(minutes=1))

    # A's stale CAS must fail; it cannot write a second done transition or nonce.
    try:
        worker_a.complete_review_pending(task_id="parallel-task", attestation=proof,
                                         now=NOW + timedelta(minutes=1))
    except AssertionError as exc:
        assert "CAS" in str(exc) or "assert" in str(exc).lower()
    else:
        raise AssertionError("stale concurrent completion must lose the CAS")

    assert backing.state["tasks"][0]["status"] == "done"
    assert backing.state["consumed_completion_nonces"] == ["e" * 32]
    assert backing.state["revision"] == 5
