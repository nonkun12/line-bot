from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_multi_lease_queue import claim_batch, fail_lease, new_state
from scripts.orca_multi_lease_retry_batch_admission import (
    AtomicRetryBatchAdmissionError,
    prepare_retry_batch_consumption,
)
from scripts.orca_signed_retry_admission import build_signed_retry_admission

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
BASE = "a" * 40
TASK_IDS = ["task-a", "task-b", "task-c"]


def fixture():
    tasks = [{
        "task_id": task_id, "base_sha": BASE, "status": "queued",
        "attempts": 0, "max_attempts": 3, "active_lease_id": None,
        "instruction_sha256": "a" * 64, "allowed_paths": ["tests/test_example.py"],
        "approval": {"task_id": task_id, "base_sha": BASE, "approval_id": "approval-" + task_id},
    } for task_id in TASK_IDS]
    workers = [{
        "owner": "worker-" + task_id, "run_id": "700001-" + str(i),
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_repository": "nonkun12/line-bot",
    } for i, task_id in enumerate(TASK_IDS)]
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
            retryable=False, now=NOW,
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
    for i, lease in enumerate(leases):
        binding = {**shared, "task_id": lease["task_id"], "lease_id": lease["lease_id"]}
        bindings.append(binding)
        admissions.append(build_signed_retry_admission(
            binding, private, key_id="test-key", now=NOW,
            approval_id="approval-" + lease["task_id"],
            nonce=str(i + 1) * 32,
        ))
    return state, bindings, admissions, public, private


def prepare(state, bindings, admissions, public, private):
    return prepare_retry_batch_consumption(
        state, admissions, bindings, public,
        expected_task_ids=TASK_IDS, now=NOW, private_key=private,
        key_id="test-key", recovery_evidence_sha256="c" * 64,
    )


def test_exact_three_signed_approvals_return_one_atomic_queue_transition():
    state, bindings, admissions, public, private = fixture()
    updated = prepare(state, bindings, admissions, public, private)
    assert updated["revision"] == state["revision"] + 1
    assert len(updated["consumed_retry_approvals"]) == 3
    assert {row["task_id"] for row in updated["consumed_retry_approvals"]} == set(TASK_IDS)
    parents = [row for row in updated["tasks"] if row["task_id"] in TASK_IDS]
    children = [row for row in updated["tasks"] if row.get("recovery_parent_task_id")]
    assert all(row["status"] == "failed" for row in parents)
    assert len(children) == 3 and all(row["status"] == "queued" for row in children)
    assert all(row["status"] == "failed" for row in state["tasks"])
    assert all(row["status"] == "failed" for row in updated["results"])


def test_missing_duplicate_or_unknown_worker_never_returns_partial_state():
    state, bindings, admissions, public, private = fixture()
    with pytest.raises(AtomicRetryBatchAdmissionError, match="exact_three"):
        prepare_retry_batch_consumption(
            state, admissions[:2], bindings[:2], public,
            expected_task_ids=TASK_IDS, now=NOW, private_key=private,
            key_id="test-key", recovery_evidence_sha256="c" * 64,
        )
    duplicate = [admissions[0], admissions[1], dict(admissions[1])]
    with pytest.raises(AtomicRetryBatchAdmissionError):
        prepare(state, bindings, duplicate, public, private)
    assert len(state["consumed_retry_approvals"]) == 0
    assert all(row["status"] == "failed" for row in state["tasks"])


def test_bad_signature_or_mismatched_source_never_returns_partial_state():
    state, bindings, admissions, public, private = fixture()
    tampered = [dict(row) for row in admissions]
    tampered[1]["source_sha"] = "9" * 40
    with pytest.raises(AtomicRetryBatchAdmissionError):
        prepare(state, bindings, tampered, public, private)
    wrong = [dict(row) for row in bindings]
    wrong[2]["source_run_attempt"] = 3
    with pytest.raises(AtomicRetryBatchAdmissionError):
        prepare(state, wrong, admissions, public, private)
    assert len(state["consumed_retry_approvals"]) == 0


def test_replay_stale_queue_revision_and_hold_fail_closed():
    state, bindings, admissions, public, private = fixture()
    updated = prepare(state, bindings, admissions, public, private)
    with pytest.raises(AtomicRetryBatchAdmissionError, match="queue_revision_mismatch"):
        prepare(updated, bindings, admissions, public, private)
    stale = [dict(row, queue_revision=row["queue_revision"] + 1) for row in bindings]
    with pytest.raises(AtomicRetryBatchAdmissionError):
        prepare(state, stale, admissions, public, private)
    held = dict(state, global_hold=True)
    with pytest.raises(AtomicRetryBatchAdmissionError, match="safety_hold_active"):
        prepare(held, bindings, admissions, public, private)
