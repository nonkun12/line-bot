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
    return lambda _: {
        "repository": "nonkun12/line-bot",
        "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
        "workflow_ref": "refs/heads/main",
        "issuer": "https://token.actions.githubusercontent.com",
        "subject_sha256": digest,
        "cryptographically_verified": True,
    }

_DEFAULT = object()

def verify(raw, expected=None, signer=_DEFAULT, replay=_DEFAULT):
    return verify_trusted_receipt_attestation(
        raw, expected=expected if expected is not None else envelope(),
        signature_verifier=verifier_for(raw) if signer is _DEFAULT else signer,
        replay_guard=(lambda *_: True) if replay is _DEFAULT else replay,
        now=NOW,
    )

def test_accepts_exact_signed_identity_with_atomic_replay_guard():
    raw = canonical_json_bytes(envelope())
    result = verify(raw, replay=lambda repo, nonce:
        repo == "nonkun12/line-bot" and nonce == "b" * 32)
    assert result["status"] == "VERIFIED"
    assert result["task_id"] == "task-1"
    assert result["lease_id"] == "lease-1"
    assert result["run_id"] == 123456
    assert result["owner"] == "worker-1"
    assert result["base_sha"] == "a" * 40

@pytest.mark.parametrize("sig,replay,reason", [
    (None, lambda *_: True, "cryptographic_verifier_unavailable"),
    (lambda _: {}, None, "replay_guard_unavailable"),
    (lambda _: (_ for _ in ()).throw(RuntimeError()), lambda *_: True,
     "cryptographic_verification_failed"),
    (lambda _: {"repository": "attacker", "cryptographically_verified": True},
     lambda *_: True, "signer_identity_mismatch:repository"),
])
def test_missing_or_untrusted_dependencies_fail_closed(sig, replay, reason):
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match=reason):
        verify(raw, signer=sig, replay=replay)

def test_accepts_runtime_completion_identity_with_base_sha_alias():
    raw = canonical_json_bytes(envelope())
    expected = {**envelope(), "base_sha": "a" * 40}
    result = verify(raw, expected=expected)
    assert result["base_sha"] == "a" * 40

def test_rejects_runtime_completion_base_sha_mismatch():
    raw = canonical_json_bytes(envelope())
    expected = {**envelope(), "base_sha": "9" * 40}
    with pytest.raises(TrustedAttestationError, match="expected_identity_mismatch:base_sha"):
        verify(raw, expected=expected)

def test_rejects_task_substitution():
    raw = canonical_json_bytes(envelope())
    expected = {**envelope(), "task_id": "other"}
    with pytest.raises(TrustedAttestationError, match="expected_identity_mismatch"):
        verify(raw, expected=expected)

def test_rejects_duplicate_json_keys():
    raw = canonical_json_bytes(envelope()).replace(
        b'"task_id":"task-1"', b'"task_id":"task-1","task_id":"other"')
    with pytest.raises(TrustedAttestationError, match="duplicate_json_key"):
        verify(raw)

def test_rejects_noncanonical_json():
    raw = b'{ "schema_version": 1 }'
    with pytest.raises(TrustedAttestationError, match="envelope_schema_mismatch"):
        verify(raw)

def test_rejects_expired_and_overlong_envelopes():
    expired = envelope()
    expired["expires_at"] = "2026-12-19T11:59:59Z"
    raw = canonical_json_bytes(expired)
    with pytest.raises(TrustedAttestationError, match="attestation_expired"):
        verify(raw, expected=expired)
    too_long = envelope()
    too_long["expires_at"] = "2026-12-19T13:00:00Z"
    raw = canonical_json_bytes(too_long)
    with pytest.raises(TrustedAttestationError, match="attestation_lifetime_invalid"):
        verify(raw, expected=too_long)

def test_replay_and_workflow_substitution_are_rejected():
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match="attestation_replayed"):
        verify(raw, replay=lambda *_: False)
    def wrong(_):
        value = verifier_for(raw)(raw)
        value["workflow_path"] = "untrusted.yml"
        return value
    with pytest.raises(TrustedAttestationError, match="signer_identity_mismatch:workflow_path"):
        verify(raw, signer=wrong)

def test_replay_store_errors_fail_closed():
    raw = canonical_json_bytes(envelope())
    def broken(*_):
        raise RuntimeError("store unavailable")
    with pytest.raises(TrustedAttestationError, match="replay_guard_unavailable"):
        verify(raw, replay=broken)

def test_partial_expected_identity_is_rejected():
    raw = canonical_json_bytes(envelope())
    with pytest.raises(TrustedAttestationError, match="complete_expected_identity_required"):
        verify(raw, expected={"task_id": "task-1"})
