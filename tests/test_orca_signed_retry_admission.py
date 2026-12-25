import base64
from datetime import datetime, timezone
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scripts.orca_signed_retry_admission import (
    SignedRetryAdmissionError, build_signed_retry_admission,
    consume_signed_retry_admission, verify_signed_retry_admission,
)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
BINDINGS = {
    "source_repository": "nonkun12/line-bot",
    "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
    "source_run_id": "50967952930", "source_run_attempt": 2,
    "source_sha": "a" * 40, "artifact_sha256": "b" * 64,
    "task_id": "task-recovery-1", "lease_id": "c" * 64,
    "queue_revision": 17, "recovery_evidence_sha256": "d" * 64,
}

def make_pair():
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    return private, {"test-key": base64.b64encode(raw).decode("ascii")}

def make_admission():
    private, public = make_pair()
    signed = build_signed_retry_admission(
        BINDINGS, private, key_id="test-key", now=NOW, ttl_seconds=600,
        approval_id="approval-1", nonce="nonce-1")
    return signed, public

def empty_state():
    return {"schema_version": 1, "revision": 4,
            "consumed_approval_ids": [], "consumed_nonces": []}

def test_valid_signature_verifies_exact_context():
    signed, public = make_admission()
    assert verify_signed_retry_admission(signed, BINDINGS, public, now=NOW) is True

@pytest.mark.parametrize("field,value", [
    ("source_run_attempt", 3), ("source_sha", "e" * 40),
    ("artifact_sha256", "f" * 64), ("task_id", "other-task"),
    ("lease_id", "9" * 64), ("queue_revision", 18),
    ("recovery_evidence_sha256", "8" * 64),
])
def test_any_source_or_task_mismatch_is_rejected(field, value):
    signed, public = make_admission()
    with pytest.raises(SignedRetryAdmissionError, match="binding_mismatch"):
        verify_signed_retry_admission(signed, {**BINDINGS, field: value}, public, now=NOW)

def test_three_worker_workflow_is_an_explicitly_trusted_signed_source():
    private, public = make_pair()
    bindings = {**BINDINGS, "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml"}
    signed = build_signed_retry_admission(
        bindings, private, key_id="test-key", now=NOW, ttl_seconds=600,
        approval_id="approval-three-worker", nonce="nonce-three-worker")
    assert verify_signed_retry_admission(signed, bindings, public, now=NOW) is True


def test_expired_unknown_key_and_bad_signature_are_rejected():
    signed, public = make_admission()
    later = datetime(2026, 12, 22, 12, 20, tzinfo=timezone.utc)
    with pytest.raises(SignedRetryAdmissionError, match="expired_or_ttl_invalid"):
        verify_signed_retry_admission(signed, BINDINGS, public, now=later)
    with pytest.raises(SignedRetryAdmissionError, match="key_untrusted"):
        verify_signed_retry_admission(signed, BINDINGS, {}, now=NOW)
    with pytest.raises(SignedRetryAdmissionError, match="signature_invalid"):
        verify_signed_retry_admission({**signed, "signature": "bad"}, BINDINGS, public, now=NOW)

def test_approval_id_and_nonce_are_consumed_once():
    signed, public = make_admission()
    updated = consume_signed_retry_admission(empty_state(), signed, BINDINGS, public, now=NOW)
    assert updated["revision"] == 5
    assert updated["consumed_approval_ids"] == ["approval-1"]
    assert updated["consumed_nonces"] == ["nonce-1"]
    with pytest.raises(SignedRetryAdmissionError, match="replay_rejected"):
        consume_signed_retry_admission(updated, signed, BINDINGS, public, now=NOW)

def test_consumption_is_pure_and_bad_scope_fails_closed():
    signed, public = make_admission()
    original = empty_state()
    consume_signed_retry_admission(original, signed, BINDINGS, public, now=NOW)
    assert original["revision"] == 4
    private, _ = make_pair()
    with pytest.raises(SignedRetryAdmissionError, match="source_workflow_untrusted"):
        build_signed_retry_admission(
            {**BINDINGS, "source_workflow": "untrusted.yml"},
            private, key_id="test-key", now=NOW)
    with pytest.raises(SignedRetryAdmissionError, match="ttl_seconds_invalid"):
        build_signed_retry_admission(BINDINGS, private, key_id="test-key", ttl_seconds=901, now=NOW)


@pytest.mark.parametrize("field,value", [
    ("source_repository", "another/repository"),
    ("source_run_id", "50967952931"),
])
def test_repository_and_run_identity_mismatches_are_rejected(field, value):
    signed, public = make_admission()
    with pytest.raises(SignedRetryAdmissionError, match="binding_mismatch"):
        verify_signed_retry_admission(signed, {**BINDINGS, field: value}, public, now=NOW)


def test_future_issued_approval_and_overlong_verifier_ttl_are_rejected():
    signed, public = make_admission()
    future = dict(signed)
    future["issued_at"] = "2026-12-22T12:01:00Z"
    with pytest.raises(SignedRetryAdmissionError, match="expired_or_ttl_invalid"):
        verify_signed_retry_admission(future, BINDINGS, public, now=NOW)
    with pytest.raises(SignedRetryAdmissionError, match="max_ttl_seconds_invalid"):
        verify_signed_retry_admission(signed, BINDINGS, public, now=NOW, max_ttl_seconds=901)


def test_duplicate_nonce_is_rejected_even_when_approval_id_differs():
    private, public = make_pair()
    first = build_signed_retry_admission(
        BINDINGS, private, key_id="test-key", now=NOW, ttl_seconds=600,
        approval_id="approval-1", nonce="shared-nonce")
    second = build_signed_retry_admission(
        BINDINGS, private, key_id="test-key", now=NOW, ttl_seconds=600,
        approval_id="approval-2", nonce="shared-nonce")
    consumed = consume_signed_retry_admission(empty_state(), first, BINDINGS, public, now=NOW)
    with pytest.raises(SignedRetryAdmissionError, match="replay_rejected"):
        consume_signed_retry_admission(consumed, second, BINDINGS, public, now=NOW)


def test_signed_payload_rejects_extra_fields_and_non_ascii_values():
    signed, public = make_admission()
    with pytest.raises(SignedRetryAdmissionError, match="signed_retry_fields_invalid"):
        verify_signed_retry_admission({**signed, "unexpected": "field"}, BINDINGS, public, now=NOW)
    tampered = dict(signed)
    tampered["task_id"] = "tâsk"
    with pytest.raises(SignedRetryAdmissionError, match="signed_retry_non_ascii_string"):
        verify_signed_retry_admission(tampered, BINDINGS, public, now=NOW)


def test_consumption_rejects_full_ledger_before_creating_overflow():
    signed, public = make_admission()
    full = {
        "schema_version": 1,
        "revision": 100000,
        "consumed_approval_ids": [f"prior-approval-{i}" for i in range(100000)],
        "consumed_nonces": [f"prior-nonce-{i}" for i in range(100000)],
    }
    with pytest.raises(SignedRetryAdmissionError, match="consumption_records_limit_reached"):
        consume_signed_retry_admission(full, signed, BINDINGS, public, now=NOW)
    assert len(full["consumed_approval_ids"]) == 100000
    assert len(full["consumed_nonces"]) == 100000


def test_queue_revision_rejects_integer_outside_jcs_safe_range():
    private, _ = make_pair()
    with pytest.raises(SignedRetryAdmissionError, match="queue_revision_invalid"):
        build_signed_retry_admission(
            {**BINDINGS, "queue_revision": 9007199254740992},
            private, key_id="test-key", now=NOW,
        )
