from datetime import datetime, timezone
import hashlib
import pytest
from scripts.trusted_receipt_attestation import (
    TrustedAttestationError, canonical_json_bytes, verify_trusted_receipt_attestation,
)
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

def envelope():
    return {
        "schema_version": 1, "repository": "nonkun12/line-bot",
        "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
        "workflow_ref": "refs/heads/main", "source_sha": "a" * 40,
        "run_id": 123456, "run_attempt": 1, "task_id": "task-1",
        "logical_task_id": "logical-1", "lease_id": "lease-1", "owner": "worker-1",
        "run_nonce": "b" * 32, "result_sha256": "c" * 64, "receipt_sha256": "d" * 64,
        "rea_sha256": "e" * 64, "recovery_decision_sha256": "f" * 64,
        "approval_sha256": "0" * 64, "issued_at": "2026-12-19T11:59:00Z",
        "expires_at": "2026-12-19T12:09:00Z",
    }

def verifier_for(raw):
    digest = hashlib.sha256(raw).hexdigest()
    return lambda _: {"repository": "nonkun12/line-bot",
        "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
        "workflow_ref": "refs/heads/main",
        "issuer": "https://token.actions.githubusercontent.com", "subject_sha256": digest, "cryptographically_verified": True}

def test_accepts_exact_signed_identity_with_atomic_replay_guard():
    raw = canonical_json_bytes(envelope())
    result = verify_trusted_receipt_attestation(raw,
        expected=envelope(),
        signature_verifier=verifier_for(raw),
        replay_guard=lambda repo, nonce: repo == "nonkun12/line-bot" and nonce == "b" * 32,
        now=NOW)
    assert result["status"] == "VERIFIED"
    assert result["task_id"] == "task-1"

@pytest.mark.parametrize("sig,replay,reason", [
    (None, lambda *_: True, "cryptographic_verifier_unavailable"),
    (lambda _: {}, None, "replay_guard_unavailable"),
    (lambda _: (_ for _ in ()).throw(RuntimeError()), lambda *_: True,
     "cryptographic_verification_failed"),
    (lambda _: {"repository": "attacker", "cryptographically_verified": True}, lambda *_: True,
     "signer_identity_mismatch:repository"),
])
def test_missing_or_untrusted_dependencies_fail_closed(sig, replay, reason):
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match=reason):
        verify_trusted_receipt_attestation(raw, expected=envelope(),
            signature_verifier=sig, replay_guard=replay, now=NOW)

def test_rejects_task_substitution():
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match="expected_identity_mismatch"):
        verify_trusted_receipt_attestation(raw, expected={**envelope(), "task_id": "other"},
            signature_verifier=verifier_for(raw), replay_guard=lambda *_: True, now=NOW)

def test_rejects_duplicate_json_keys():
    raw = canonical_json_bytes(envelope()).replace(b'"task_id":"task-1"',
        b'"task_id":"task-1","task_id":"other"')
    with pytest.raises(TrustedAttestationError, match="duplicate_json_key"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=lambda _: {}, replay_guard=lambda *_: True, now=NOW)

def test_rejects_noncanonical_json():
    raw = b'{ "schema_version": 1 }'
    with pytest.raises(TrustedAttestationError, match="envelope_schema_mismatch"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=lambda _: {}, replay_guard=lambda *_: True, now=NOW)

def test_rejects_expired_and_overlong_envelopes():
    expired = envelope(); expired["expires_at"] = "2026-12-19T11:59:59Z"
    raw = canonical_json_bytes(expired)
    with pytest.raises(TrustedAttestationError, match="attestation_expired"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=verifier_for(raw), replay_guard=lambda *_: True, now=NOW)
    long = envelope(); long["expires_at"] = "2026-12-19T13:00:00Z"
    raw = canonical_json_bytes(long)
    with pytest.raises(TrustedAttestationError, match="attestation_lifetime_invalid"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=verifier_for(raw), replay_guard=lambda *_: True, now=NOW)

def test_replay_and_workflow_substitution_are_rejected():
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match="attestation_replayed"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=verifier_for(raw), replay_guard=lambda *_: False, now=NOW)
    def wrong(_):
        value = verifier_for(raw)(raw); value["workflow_path"] = "untrusted.yml"; return value
    with pytest.raises(TrustedAttestationError, match="signer_identity_mismatch:workflow_path"):
        verify_trusted_receipt_attestation(raw, expected={"task_id": "task-1"},
            signature_verifier=wrong, replay_guard=lambda *_: True, now=NOW)
