import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_recovery_retry_cas_admission import (
    consume_and_persist_signed_retry_admission,
)
from scripts.orca_signed_retry_admission import (
    SignedRetryAdmissionError,
    build_signed_retry_admission,
)
from scripts.orca_github_recovery_replay_store import (
    RecoveryCASConflict,
    RecoveryCASStoreError,
    GitHubRecoveryReplayStateStore,
)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
BINDINGS = {
    "source_repository": "nonkun12/line-bot",
    "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
    "source_run_id": "50967952930",
    "source_run_attempt": 2,
    "source_sha": "a" * 40,
    "artifact_sha256": "b" * 64,
    "task_id": "task-recovery-1",
    "lease_id": "c" * 64,
    "queue_revision": 17,
    "recovery_evidence_sha256": "d" * 64,
}


class FakeCASStore(GitHubRecoveryReplayStateStore):
    def __init__(self, *, conflict=False, fail_readback=False):
        self.state = {
            "schema_version": 1,
            "revision": 4,
            "consumed_approval_ids": [],
            "consumed_nonces": [],
        }
        self.blob = "1" * 40
        self.conflict = conflict
        self.fail_readback = fail_readback
        self.commits = 0

    def load(self):
        if self.fail_readback and self.commits:
            raise RecoveryCASStoreError("readback_unavailable")
        return self.blob, self.state.copy() | {
            "consumed_approval_ids": list(self.state["consumed_approval_ids"]),
            "consumed_nonces": list(self.state["consumed_nonces"]),
        }

    def commit(self, *, expected_blob_sha, new_state):
        if self.conflict or expected_blob_sha != self.blob:
            raise RecoveryCASConflict("recovery_state_cas_conflict")
        self.commits += 1
        self.state = new_state
        self.blob = "2" * 40
        self.load()  # Simulate mandatory exact read-back.
        return "3" * 40


def signed_pair():
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public = {"test-key": base64.b64encode(raw).decode("ascii")}
    admission = build_signed_retry_admission(
        BINDINGS, private, key_id="test-key", ttl_seconds=600,
        now=NOW, approval_id="approval-1", nonce="nonce-1",
    )
    return admission, public


def test_valid_admission_is_persisted_before_returning():
    store = FakeCASStore()
    admission, public = signed_pair()
    result = consume_and_persist_signed_retry_admission(
        store, admission, BINDINGS, public, now=NOW
    )
    assert result["status"] == "CONSUMED_DURABLY"
    assert result["revision"] == 5
    assert result["execution_authorized"] is False
    assert result["retry_dispatch_authorized"] is False
    assert store.state["consumed_approval_ids"] == ["approval-1"]
    assert store.state["consumed_nonces"] == ["nonce-1"]
    assert store.commits == 1


def test_replay_is_rejected_without_second_commit():
    store = FakeCASStore()
    admission, public = signed_pair()
    consume_and_persist_signed_retry_admission(store, admission, BINDINGS, public, now=NOW)
    with pytest.raises(SignedRetryAdmissionError, match="replay_rejected"):
        consume_and_persist_signed_retry_admission(
            store, admission, BINDINGS, public, now=NOW
        )
    assert store.commits == 1


def test_cas_conflict_fails_closed_without_authorization():
    store = FakeCASStore(conflict=True)
    admission, public = signed_pair()
    with pytest.raises(RecoveryCASConflict):
        consume_and_persist_signed_retry_admission(
            store, admission, BINDINGS, public, now=NOW
        )
    assert store.commits == 0


def test_invalid_signature_does_not_write_state():
    store = FakeCASStore()
    admission, public = signed_pair()
    admission["signature"] = "invalid"
    with pytest.raises(SignedRetryAdmissionError):
        consume_and_persist_signed_retry_admission(
            store, admission, BINDINGS, public, now=NOW
        )
    assert store.commits == 0


def test_store_read_failure_fails_closed():
    store = FakeCASStore()
    store.fail_readback = True
    admission, public = signed_pair()
    # Initial load is available; subsequent read-back fails.
    original_commit = store.commit
    def commit_then_enable_failure(*, expected_blob_sha, new_state):
        result = original_commit(expected_blob_sha=expected_blob_sha, new_state=new_state)
        store.fail_readback = True
        return result
    store.commit = commit_then_enable_failure
    with pytest.raises(RecoveryCASStoreError):
        consume_and_persist_signed_retry_admission(
            store, admission, BINDINGS, public, now=NOW
        )
