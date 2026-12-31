from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import verify_ed25519_approval
from scripts.orca_multi_lease_queue import claim_batch, fail_lease, new_state
from scripts.orca_multi_lease_retry_batch_admission import prepare_retry_batch_consumption
from scripts.orca_recovery_retry_workflow import sign_failed_worker_receipts
from scripts.orca_signed_retry_admission import build_signed_retry_admission

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
BASE = "a" * 40
PARENTS = ["parent-a", "parent-b", "parent-c"]
SOURCE = ".github/workflows/orca-three-worker-goal-runtime.yml"


def _fixture():
    tasks = [{
        "task_id": task_id, "base_sha": BASE, "status": "queued",
        "attempts": 0, "max_attempts": 1, "active_lease_id": None,
        "instruction_sha256": ("1" if i == 0 else "2" if i == 1 else "3") * 64,
        "allowed_paths": [f"tests/test_{i}.py"],
        "approval": {"task_id": task_id, "base_sha": BASE},
    } for i, task_id in enumerate(PARENTS)]
    workers = [{
        "owner": f"worker-{i}", "run_id": f"700001-{i}",
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_workflow": SOURCE, "source_repository": "nonkun12/line-bot",
    } for i in range(3)]
    state, leases = claim_batch(
        new_state(tasks=tasks), expected_revision=0, workers=workers,
        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
        now=NOW, task_ids=PARENTS,
    )
    for lease in leases:
        state = fail_lease(
            state, expected_revision=state["revision"],
            lease_id=lease["lease_id"], owner=lease["owner"],
            run_id=lease["run_id"], base_sha=BASE,
            evidence_sha256=("d" if lease["task_id"] == PARENTS[0] else
                             "e" if lease["task_id"] == PARENTS[1] else "f") * 64,
            retryable=False, now=NOW,
        )
    private = Ed25519PrivateKey.generate()
    public = {"test-key": base64.b64encode(
        private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )).decode("ascii")}
    shared = {
        "source_repository": "nonkun12/line-bot", "source_workflow": SOURCE,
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
            approval_id=f"parent-approval-{i}", nonce=f"{i + 1}" * 32,
        ))
    return state, bindings, admissions, public, private


def test_exact_three_child_tasks_are_created_atomically_and_parents_stay_failed():
    state, bindings, admissions, public, private = _fixture()
    updated = prepare_retry_batch_consumption(
        state, admissions, bindings, public, expected_task_ids=PARENTS,
        now=NOW, create_child_tasks=True, private_key=private, key_id="test-key",
        recovery_evidence_sha256="c" * 64,
    )
    assert updated["revision"] == state["revision"] + 1
    parents = {row["task_id"]: row for row in updated["tasks"] if row["task_id"] in PARENTS}
    children = [row for row in updated["tasks"] if row.get("recovery_parent_task_id")]
    assert len(children) == 3
    assert all(parents[parent]["status"] == "failed" for parent in PARENTS)
    assert all(parents[parent]["max_attempts"] == 1 for parent in PARENTS)
    assert all(row["status"] == "queued" and row["attempts"] == 0 for row in children)
    assert all(row["max_attempts"] == 1 for row in children)
    assert {row["recovery_parent_task_id"] for row in children} == set(PARENTS)
    assert len({row["task_id"] for row in children}) == 3
    assert len(updated["consumed_retry_approvals"]) == 3
    assert all(row.get("child_task_id") for row in updated["consumed_retry_approvals"])
    for child in children:
        assert verify_ed25519_approval(child["approval"], child, public, now=NOW) is True


def test_child_approval_rejects_parent_or_failure_evidence_tampering():
    state, bindings, admissions, public, private = _fixture()
    updated = prepare_retry_batch_consumption(
        state, admissions, bindings, public, expected_task_ids=PARENTS,
        now=NOW, create_child_tasks=True, private_key=private, key_id="test-key",
        recovery_evidence_sha256="c" * 64,
    )
    child = next(row for row in updated["tasks"] if row.get("recovery_parent_task_id"))
    tampered = dict(child)
    tampered["recovery_source_evidence_sha256"] = "9" * 64
    with pytest.raises(ValueError, match="child_approval_scope_mismatch"):
        verify_ed25519_approval(child["approval"], tampered, public, now=NOW)


def test_child_approval_cannot_be_replayed_for_another_child():
    state, bindings, admissions, public, private = _fixture()
    updated = prepare_retry_batch_consumption(
        state, admissions, bindings, public, expected_task_ids=PARENTS,
        now=NOW, create_child_tasks=True, private_key=private, key_id="test-key",
        recovery_evidence_sha256="c" * 64,
    )
    children = [row for row in updated["tasks"] if row.get("recovery_parent_task_id")]
    altered = dict(children[1])
    altered["approval"] = children[0]["approval"]
    with pytest.raises(ValueError, match="child_approval_scope_mismatch"):
        verify_ed25519_approval(altered["approval"], altered, public, now=NOW)



def test_exhausted_parent_receipt_can_only_be_signed_for_child_retry():
    private = Ed25519PrivateKey.generate()
    task = {
        "task_id": "parent-exhausted", "base_sha": BASE, "status": "failed",
        "attempts": 1, "max_attempts": 1, "active_lease_id": None,
        "instruction_sha256": "1" * 64, "allowed_paths": ["tests/test_child.py"],
    }
    receipt = {
        "task_id": task["task_id"], "lease_id": "2" * 64,
        "status": "failed", "attempt": 1, "base_sha": BASE,
        "source_repository": "nonkun12/line-bot", "source_workflow": SOURCE,
        "source_run_id": "700001", "source_run_attempt": 2,
        "evidence_sha256": "d" * 64,
        "recovery_ai_hold": {
            "decision": "HOLD", "fingerprint": "d" * 64,
            "requires_human": True,
        },
    }
    state = {"tasks": [task], "results": [receipt]}
    kwargs = {
        "repository": "nonkun12/line-bot", "workflow": SOURCE,
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_sha": BASE, "private": private, "key_id": "test-key",
    }
    with pytest.raises(ValueError, match="failed_receipt_task_binding_invalid"):
        sign_failed_worker_receipts(state, **kwargs)
    bundle = sign_failed_worker_receipts(
        state, **kwargs, allow_exhausted_parent_for_child=True,
    )
    assert len(bundle["receipts"]) == 1
    assert bundle["receipts"][0]["task_id"] == task["task_id"]
    assert task["status"] == "failed" and task["max_attempts"] == 1
