from datetime import datetime, timezone

import pytest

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


def test_runtime_claim_selects_only_requested_task_without_consuming_fifo_head():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    def admit(task_id, approval_id):
        task = {"task_id": task_id, "base_sha": "b" * 40,
                "allowed_paths": ["tests/test_orca_queue_engine.py"],
                "instruction_sha256": "c" * 64}
        approval = {"approval_id": approval_id, "task_id": task_id,
                    "base_sha": task["base_sha"], "allowed_paths": task["allowed_paths"],
                    "instruction_sha256": task["instruction_sha256"],
                    "expires_at": "2026-12-08T13:00:00Z"}
        runtime.admit(task, approval, now=NOW)
    admit("first", "approval-first")
    admit("requested", "approval-requested")
    _, claimed = runtime.claim(owner="worker", run_id="run-exact",
                               expected_task_id="requested", now=NOW)
    assert claimed["task_id"] == "requested"
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["tasks"][1]["status"] == "claimed"


def test_runtime_claim_rejects_unknown_requested_task_without_mutation():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    with pytest.raises(ValueError, match="requested_task_not_queued"):
        runtime.claim(owner="worker", run_id="run-exact",
                      expected_task_id="missing", now=NOW)
    assert store.state["revision"] == 1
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


def test_runtime_persists_expired_terminal_lease_as_nonclaimable():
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
        assert "queue_has_nonclaimable_tasks" in str(exc)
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
