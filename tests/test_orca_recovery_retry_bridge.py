import base64
import json
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_recovery_attestations import _RECEIPT_FIELDS, _RETRY_FIELDS
from scripts.orca_recovery_evidence_bridge import admit_signed_recovery_retry
from scripts.orca_multi_lease_queue import MultiLeaseError, claim_batch, new_state


NOW = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)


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


def _signed(fields, private, row):
    payload = json.dumps(
        {key: row[key] for key in fields},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()
    return {**row, "signature": base64.b64encode(private.sign(payload)).decode()}


def test_signed_retry_bridge_verifies_both_signatures_and_quarantines_for_review():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    keys = {"k1": base64.b64encode(public).decode()}
    task = {
        "task_id": "retry-1", "status": "failed", "base_sha": "a" * 40,
        "attempts": 1, "max_attempts": 3, "active_lease_id": None,
        "instruction_sha256": "b" * 64, "allowed_paths": ["tests/test_retry.py"],
    }
    receipt = {
        "lease_id": "c" * 64, "task_id": "retry-1", "owner": "worker",
        "run_id": "9001", "base_sha": "a" * 40, "status": "failed",
        "attempt": 1, "evidence_sha256": "d" * 64, "recorded_at": "2026-12-28T00:59:00Z",
        "source_run_id": "8001", "source_run_attempt": 1,
        "source_workflow": "worker.yml", "source_repository": "nonkun12/line-bot",
    }
    state = new_state(tasks=[task])
    state["results"].append(receipt)
    store = MemoryStore(state)
    receipt_envelope = _signed(_RECEIPT_FIELDS, private, {
        "schema_version": 1, "repository": "nonkun12/line-bot",
        "workflow": "worker.yml", "source_run_id": "8001",
        "source_run_attempt": 1, "task_id": "retry-1", "lease_id": "c" * 64,
        "base_sha": "a" * 40, "instruction_sha256": "b" * 64,
        "allowed_paths": ["tests/test_retry.py"], "result_status": "failed",
        "evidence_sha256": "d" * 64, "issued_at": "2026-12-28T00:59:00Z",
        "expires_at": "2026-12-28T01:10:00Z", "key_id": "k1",
        "nonce": "e" * 32, "reason_code": "worker_failure_receipt",
    })
    approval = _signed(_RETRY_FIELDS, private, {
        "schema_version": 1, "approval_id": "approval-retry-1",
        "action": "RETRY", "repository": "nonkun12/line-bot",
        "workflow": "worker.yml", "source_run_id": "8001",
        "source_run_attempt": 1, "task_id": "retry-1",
        "failed_receipt_sha256": "d" * 64, "proposed_retry_attempt": 2,
        "base_sha": "a" * 40, "allowed_paths": ["tests/test_retry.py"],
        "issued_at": "2026-12-28T00:59:00Z", "expires_at": "2026-12-28T01:10:00Z",
        "key_id": "k1", "nonce": "f" * 32,
    })
    result = admit_signed_recovery_retry(
        store=store, approval=approval, signed_worker_receipt=receipt_envelope,
        public_keys=keys, now=NOW,
    )
    assert result["status"] == "RETRY_APPROVAL_CONSUMED"
    assert result["workers_started"] is False
    assert result["queued_for_execution"] is False
    assert result["review_pending"] is True
    assert result["execution_authorized"] is False
    assert store.state["tasks"][0]["status"] == "review_pending"
    with __import__("pytest").raises(MultiLeaseError, match="queue_empty"):
        claim_batch(
            store.state, expected_revision=1,
            workers=[{"owner": "worker-2", "run_id": "9002"}],
            approval_verifier=lambda _a, _t: True,
            task_validator=lambda _t: True, max_claims=1, now=NOW,
        )
    assert store.state["consumed_retry_approvals"][0]["approval_id"] == "approval-retry-1"
    assert store.state["revision"] == 1


def test_signed_retry_bridge_rejects_tampered_worker_receipt_without_commit():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    keys = {"k1": base64.b64encode(public).decode()}
    state = new_state(tasks=[{
        "task_id": "retry-2", "status": "failed", "base_sha": "a" * 40,
        "attempts": 1, "max_attempts": 3, "active_lease_id": None,
        "instruction_sha256": "b" * 64, "allowed_paths": ["tests/test_retry.py"],
    }])
    state["results"].append({
        "lease_id": "c" * 64, "task_id": "retry-2", "status": "failed",
        "base_sha": "a" * 40, "evidence_sha256": "d" * 64,
        "source_run_id": "8002", "source_run_attempt": 1,
        "source_workflow": "worker.yml", "source_repository": "nonkun12/line-bot",
    })
    store = MemoryStore(state)
    bad_receipt = {"schema_version": 1, "repository": "nonkun12/line-bot",
        "workflow": "worker.yml", "source_run_id": "8002", "source_run_attempt": 1,
        "task_id": "retry-2", "lease_id": "c" * 64, "base_sha": "a" * 40,
        "instruction_sha256": "b" * 64, "allowed_paths": ["tests/test_retry.py"],
        "result_status": "failed", "evidence_sha256": "d" * 64,
        "issued_at": "2026-12-28T00:59:00Z", "expires_at": "2026-12-28T01:10:00Z",
        "key_id": "k1", "nonce": "e" * 32, "reason_code": "worker_failure_receipt",
        "signature": base64.b64encode(b"x" * 64).decode()}
    approval = {"schema_version": 1, "approval_id": "a2", "action": "RETRY",
        "repository": "nonkun12/line-bot", "workflow": "worker.yml",
        "source_run_id": "8002", "source_run_attempt": 1, "task_id": "retry-2",
        "failed_receipt_sha256": "d" * 64, "proposed_retry_attempt": 2,
        "base_sha": "a" * 40, "allowed_paths": ["tests/test_retry.py"],
        "issued_at": "2026-12-28T00:59:00Z", "expires_at": "2026-12-28T01:10:00Z",
        "key_id": "k1", "nonce": "f" * 32, "signature": base64.b64encode(b"y" * 64).decode()}
    import pytest
    from scripts.orca_recovery_evidence_bridge import RecoveryEvidenceBridgeError
    with pytest.raises(RecoveryEvidenceBridgeError):
        admit_signed_recovery_retry(
            store=store, approval=approval, signed_worker_receipt=bad_receipt,
            public_keys=keys, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["revision"] == 0
