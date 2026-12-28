from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_multi_lease_queue import claim_batch, fail_lease, new_state
from scripts.orca_multi_lease_retry_admission import (
    AtomicRetryAdmissionError,
    consume_retry_admission_atomically,
)
from scripts.orca_signed_retry_admission import build_signed_retry_admission

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


class FakeStore:
    def __init__(self, state):
        self.state = state
        self.ref_sha = "1" * 40

    def load(self):
        return self.ref_sha, self.state

    def commit(self, *, expected_ref_sha, new_state):
        if expected_ref_sha != self.ref_sha:
            raise RuntimeError("stale_ref")
        if new_state["revision"] != self.state["revision"] + 1:
            raise RuntimeError("revision_not_sequential")
        self.state = new_state
        self.ref_sha = "2" * 40
        return self.ref_sha


def fixture():
    task = {
        "task_id": "task-1",
        "base_sha": BASE,
        "status": "queued",
        "attempts": 0,
        "max_attempts": 3,
        "active_lease_id": None,
        "approval": {"task_id": "task-1", "base_sha": BASE, "approval_id": "task-approval"},
    }
    state, leases = claim_batch(
        new_state(tasks=[task]),
        expected_revision=0,
        workers=[{
            "owner": "worker-a",
            "run_id": "700001:1",
            "source_run_id": "700001",
            "source_run_attempt": 2,
            "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
            "source_repository": "nonkun12/line-bot",
        }],
        approval_verifier=lambda *_: True,
        task_validator=lambda *_: True,
        now=NOW,
    )
    lease = leases[0]
    # The queue claim itself must bind the complete source identity before
    # the lease is committed; tests must not retrofit provenance afterwards.
    state = fail_lease(
        state, expected_revision=state["revision"],
        lease_id=lease["lease_id"], owner=lease["owner"], run_id=lease["run_id"],
        base_sha=BASE, evidence_sha256="d" * 64, now=NOW,
    )
    bindings = {
        "source_repository": "nonkun12/line-bot",
        "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": "700001",
        "source_run_attempt": 2,
        "source_sha": BASE,
        "artifact_sha256": "b" * 64,
        "task_id": "task-1",
        "lease_id": lease["lease_id"],
        "queue_revision": state["revision"],
        "recovery_evidence_sha256": "c" * 64,
    }
    private = Ed25519PrivateKey.generate()
    public = {
        "test-key": base64.b64encode(
            private.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
    }
    admission = build_signed_retry_admission(
        bindings, private, key_id="test-key", now=NOW,
        approval_id="approval-1", nonce="nonce-1",
    )
    return FakeStore(state), bindings, admission, public, private


def test_signed_retry_admission_and_nonce_commit_in_same_queue_revision():
    store, bindings, admission, public, _private = fixture()
    result = consume_retry_admission_atomically(
        store, admission, bindings, public, now=NOW
    )
    assert result["status"] == "CONSUMED_FOR_REVIEW"
    assert result["queue_revision"] == 3
    assert store.state["retry_admission_ledger"]["consumed_nonces"] == ["nonce-1"]
    assert store.state["retry_admission_ledger"]["consumed_approval_ids"] == ["approval-1"]
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_stale_signed_admission_is_rejected_by_queue_revision():
    store, bindings, admission, public, _private = fixture()
    consume_retry_admission_atomically(store, admission, bindings, public, now=NOW)
    # The original signature is bound to revision 1; after commit the queue is
    # revision 2, so stale replay is rejected before nonce-ledger evaluation.
    with pytest.raises(AtomicRetryAdmissionError, match="queue_revision_mismatch"):
        consume_retry_admission_atomically(store, admission, bindings, public, now=NOW)


def test_nonce_replay_is_rejected_even_with_current_queue_revision():
    store, bindings, admission, public, private = fixture()
    consume_retry_admission_atomically(store, admission, bindings, public, now=NOW)
    # Re-sign the same approval/nonce against the new revision to reach the
    # replay ledger check rather than the earlier stale-revision guard.
    current_bindings = {**bindings, "queue_revision": store.state["revision"]}
    current_admission = build_signed_retry_admission(
        current_bindings, private, key_id="test-key", now=NOW,
        approval_id=admission["approval_id"], nonce=admission["nonce"],
    )
    with pytest.raises(AtomicRetryAdmissionError, match="replay_rejected"):
        consume_retry_admission_atomically(
            store, current_admission, current_bindings, public, now=NOW
        )
    assert store.state["revision"] == 3


def test_queue_revision_or_lease_provenance_mismatch_fails_closed():
    store, bindings, admission, public, _private = fixture()
    with pytest.raises(AtomicRetryAdmissionError, match="queue_revision_mismatch"):
        consume_retry_admission_atomically(
            store, admission, {**bindings, "queue_revision": 99}, public, now=NOW
        )
    with pytest.raises(AtomicRetryAdmissionError, match="retry_failure_provenance_mismatch"):
        consume_retry_admission_atomically(
            store, admission, {**bindings, "source_run_attempt": 3}, public, now=NOW
        )
    assert store.state["revision"] == 2
    assert "retry_admission_ledger" not in store.state


def test_commit_conflict_never_returns_consumed_status():
    store, bindings, admission, public, _private = fixture()
    original_commit = store.commit

    def conflict(**_kwargs):
        raise RuntimeError("stale_ref")

    store.commit = conflict
    with pytest.raises(AtomicRetryAdmissionError, match="retry_admission_atomic_consume_failed"):
        consume_retry_admission_atomically(store, admission, bindings, public, now=NOW)
    assert "retry_admission_ledger" not in store.state
    store.commit = original_commit


def test_source_repository_and_workflow_mismatch_fail_closed():
    store, bindings, admission, public, _private = fixture()
    with pytest.raises(AtomicRetryAdmissionError, match="retry_failure_provenance_mismatch"):
        consume_retry_admission_atomically(
            store, admission, {**bindings, "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml"}, public, now=NOW
        )
    with pytest.raises(AtomicRetryAdmissionError, match="retry_failure_provenance_mismatch"):
        consume_retry_admission_atomically(
            store, admission, {**bindings, "source_repository": "attacker/fork"}, public, now=NOW
        )
    assert store.state["revision"] == 2
    assert "retry_admission_ledger" not in store.state
