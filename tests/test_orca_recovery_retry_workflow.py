import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_multi_lease_queue import MultiLeaseError, claim_batch, new_state
from scripts.orca_recovery_retry_workflow import (
    consume_workflow_retry, sign_failed_worker_receipts,
)


NOW = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)


class MemoryStore:
    def __init__(self, state):
        self.ref = "a" * 40
        self.state = state

    def load(self):
        return self.ref, self.state

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.ref
        self.state = new_state
        self.ref = "b" * 40
        return self.ref


def _keys(private):
    raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return {"iphone-ed25519-01": base64.b64encode(raw).decode("ascii")}


def _failed_state():
    task = {
        "task_id": "e2e-retry-task",
        "status": "failed",
        "base_sha": "a" * 40,
        "attempts": 1,
        "max_attempts": 3,
        "active_lease_id": None,
        "instruction_sha256": "b" * 64,
        "allowed_paths": ["tests/test_retry.py"],
    }
    state = new_state(tasks=[task])
    state["results"].append({
        "lease_id": "c" * 64,
        "task_id": task["task_id"],
        "owner": "github-actions:owner:worker-1",
        "run_id": "9001:1",
        "base_sha": "a" * 40,
        "status": "failed",
        "attempt": 1,
        "evidence_sha256": "d" * 64,
        "recorded_at": "2026-12-29T00:59:00Z",
        "source_run_id": "8001",
        "source_run_attempt": 2,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_repository": "nonkun12/line-bot",
        "recovery_ai_hold": {
            "decision": "HOLD",
            "reason_code": "worker_failure_receipt",
            "fingerprint": "d" * 64,
            "requires_human": True,
            "retry_authorized": False,
            "resume_authorized": False,
            "hold_clear_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        },
    })
    return state


def test_workflow_signs_exact_failed_receipt_and_consumes_protected_retry_once():
    private = Ed25519PrivateKey.generate()
    keys = _keys(private)
    state = _failed_state()
    workflow = ".github/workflows/orca-three-worker-goal-runtime.yml"
    bundle = sign_failed_worker_receipts(
        state,
        repository="nonkun12/line-bot",
        workflow=workflow,
        source_run_id="8001",
        source_run_attempt=2,
        source_sha="a" * 40,
        private=private,
        key_id="iphone-ed25519-01",
        now=NOW,
    )
    assert len(bundle["receipts"]) == 1
    store = MemoryStore(state)
    result = consume_workflow_retry(
        store=store,
        signed_receipt_bundle=bundle,
        task_id="e2e-retry-task",
        repository="nonkun12/line-bot",
        workflow=workflow,
        source_run_id="8001",
        source_run_attempt=2,
        source_sha="a" * 40,
        private=private,
        public_keys=keys,
        key_id="iphone-ed25519-01",
        now=NOW,
    )
    assert result["status"] == "RETRY_APPROVAL_CONSUMED"
    assert result["signed_receipt_verified"] is True
    assert result["protected_environment_approval_attested"] is True
    assert result["workers_started"] is False
    assert result["repair_executed"] is False
    assert result["review_pending"] is True
    assert store.state["tasks"][0]["status"] == "review_pending"
    with pytest.raises(MultiLeaseError, match="queue_empty"):
        claim_batch(
            store.state,
            expected_revision=1,
            workers=[{"owner": "worker-2", "run_id": "9002"}],
            approval_verifier=lambda _a, _t: True,
            task_validator=lambda _t: True,
            max_claims=1,
            now=NOW,
        )


def test_workflow_rejects_receipt_from_different_source_run():
    private = Ed25519PrivateKey.generate()
    bundle = sign_failed_worker_receipts(
        _failed_state(),
        repository="nonkun12/line-bot",
        workflow=".github/workflows/orca-three-worker-goal-runtime.yml",
        source_run_id="8001",
        source_run_attempt=2,
        source_sha="a" * 40,
        private=private,
        key_id="iphone-ed25519-01",
        now=NOW,
    )
    store = MemoryStore(_failed_state())
    with pytest.raises(ValueError, match="signed_receipt_bundle_source_mismatch"):
        consume_workflow_retry(
            store=store,
            signed_receipt_bundle=bundle,
            task_id="e2e-retry-task",
            repository="nonkun12/line-bot",
            workflow=".github/workflows/orca-three-worker-goal-runtime.yml",
            source_run_id="8002",
            source_run_attempt=2,
            source_sha="a" * 40,
            private=private,
            public_keys=_keys(private),
            key_id="iphone-ed25519-01",
            now=NOW,
        )
    assert store.state["revision"] == 0


def test_workflow_rejects_private_key_not_matching_trusted_public_key():
    private = Ed25519PrivateKey.generate()
    other = Ed25519PrivateKey.generate()
    with pytest.raises(ValueError, match="approval_private_public_key_mismatch"):
        consume_workflow_retry(
            store=MemoryStore(_failed_state()),
            signed_receipt_bundle={"source": {}, "receipts": []},
            task_id="e2e-retry-task",
            repository="nonkun12/line-bot",
            workflow=".github/workflows/orca-three-worker-goal-runtime.yml",
            source_run_id="8001",
            source_run_attempt=2,
            source_sha="a" * 40,
            private=private,
            public_keys=_keys(other),
            key_id="iphone-ed25519-01",
            now=NOW,
        )
