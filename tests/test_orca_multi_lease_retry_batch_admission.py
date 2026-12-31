from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_multi_lease_queue import claim_batch, fail_lease, new_state
from scripts.orca_multi_lease_retry_batch_admission import (
    AtomicRetryBatchAdmissionError,
    consume_retry_batch_atomically,
)
from scripts.orca_signed_retry_admission import build_signed_retry_admission

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
BASE = "a" * 40
TASK_IDS = ["task-a", "task-b", "task-c"]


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
    tasks = [{
        "task_id": task_id, "base_sha": BASE, "status": "queued",
        "attempts": 0, "max_attempts": 3, "active_lease_id": None,
        "approval": {"task_id": task_id, "base_sha": BASE, "approval_id": "approval-" + task_id},
    } for task_id in TASK_IDS]
    workers = [{
        "owner": "worker-" + task_id, "run_id": "700001:1",
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_repository": "nonkun12/line-bot",
    } for task_id in TASK_IDS]
    state, leases = claim_batch(
        new_state(tasks=tasks), expected_revision=0, workers=workers,
        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
        now=NOW, task_ids=TASK_IDS,
    )
    for lease in leases:
        state = fail_lease(
            state, expected_revision=state["revision"],
            lease_id=lease["lease_id"], owner=lease["owner"],
            run_id=lease["run_id"], base_sha=BASE,
            evidence_sha256=("d" if lease["task_id"] == "task-a" else
                             "e" if lease["task_id"] == "task-b" else "f") * 64,
            now=NOW,
        )
    private = Ed25519PrivateKey.generate()
    public = {"test-key": base64.b64encode(
        private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )).decode("ascii")}
    shared = {
        "source_repository": "nonkun12/line-bot",
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_sha": BASE, "artifact_sha256": "b" * 64,
        "queue_revision": state["revision"], "recovery_evidence_sha256": "c" * 64,
    }
    bindings, admissions = [], []
    for lease in leases:
        binding = {**shared, "task_id": lease["task_id"], "lease_id": lease["lease_id"]}
        bindings.append(binding)
        admissions.append(build_signed_retry_admission(
            binding, private, key_id="test-key", now=NOW,
            approval_id="approval-" + lease["task_id"],
            nonce=("1" if lease["task_id"] == "task-a" else
                   "2" if lease["task_id"] == "task-b" else "3") * 32,
        ))
    return FakeStore(state), bindings, admissions, public


def test_exact_three_signed_approvals_consumed_in_one_queue_cas():
    store, bindings, admissions, public = fixture()
    before_revision = store.state["revision"]
    result = consume_retry_batch_atomically(
        store, admissions, bindings, public,
        expected_task_ids=TASK_IDS, now=NOW,
    )
    assert result["status"] == "BATCH_CONSUMED_FOR_REVIEW"
    assert result["task_ids"] == TASK_IDS
    assert result["queue_revision"] == before_revision + 1
    assert store.state["retry_admission_ledger"]["revision"] == 3
    assert len(store.state["retry_admission_ledger"]["consumed_nonces"]) == 3
    assert all(row["status"] == "failed" for row in store.state["tasks"])
    for field in ("retry_authorized", "dispatch_authorized", "repair_executed",
                  "hold_clear_authorized", "resume_authorized",
                  "patch_authorized", "merge_deploy_authorized"):
        assert result[field] is False


def test_missing_or_duplicate_worker_never_consumes_partial_batch():
    store, bindings, admissions, public = fixture()
    before = store.state
    with pytest.raises(AtomicRetryBatchAdmissionError, match="exact_three"):
        consume_retry_batch_atomically(
            store, admissions[:2], bindings[:2], public,
            expected_task_ids=TASK_IDS, now=NOW,
        )
    with pytest.raises(AtomicRetryBatchAdmissionError):
        consume_retry_batch_atomically(
            store, [admissions[0], admissions[1], admissions[1]],
            bindings, public, expected_task_ids=TASK_IDS, now=NOW,
        )
    assert store.state is before


def test_one_invalid_signature_or_binding_leaves_all_three_unconsumed():
    store, bindings, admissions, public = fixture()
    before = store.state
    tampered = [dict(row) for row in admissions]
    tampered[1]["source_sha"] = "9" * 40
    with pytest.raises(AtomicRetryBatchAdmissionError):
        consume_retry_batch_atomically(
            store, tampered, bindings, public,
            expected_task_ids=TASK_IDS, now=NOW,
        )
    assert store.state is before
    wrong = [dict(row) for row in bindings]
    wrong[2]["source_run_attempt"] = 3
    with pytest.raises(AtomicRetryBatchAdmissionError):
        consume_retry_batch_atomically(
            store, admissions, wrong, public,
            expected_task_ids=TASK_IDS, now=NOW,
        )
    assert store.state is before


def test_stale_queue_revision_and_cas_conflict_fail_closed():
    store, bindings, admissions, public = fixture()
    stale = [dict(row, queue_revision=row["queue_revision"] + 1) for row in bindings]
    with pytest.raises(AtomicRetryBatchAdmissionError, match="shared_binding"):
        consume_retry_batch_atomically(
            store, admissions, stale, public,
            expected_task_ids=TASK_IDS, now=NOW,
        )
    original_commit = store.commit
    store.commit = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("stale_ref"))
    with pytest.raises(AtomicRetryBatchAdmissionError, match="atomic_consume_failed"):
        consume_retry_batch_atomically(
            store, admissions, bindings, public,
            expected_task_ids=TASK_IDS, now=NOW,
        )
    assert "retry_admission_ledger" not in store.state
    store.commit = original_commit
