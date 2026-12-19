import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import (
    ApprovalVerificationError, build_ed25519_verifier, canonical_payload,
    verify_ed25519_approval,
)


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
TASK = {
    "task_id": "task-1", "base_sha": "a" * 40,
    "allowed_paths": ["tests/test_orca_queue_engine.py"],
    "instruction_sha256": "c" * 64,
}


def signed_approval():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    approval = {
        "schema_version": 1, "approval_id": "approval-1", "task_id": "task-1",
        "logical_task_id": "task-1", "source_task_id": "", "retry_authorization_id": "",
        "base_sha": "a" * 40, "allowed_paths": list(TASK["allowed_paths"]),
        "instruction_sha256": TASK["instruction_sha256"],
        "issued_at": "2026-12-08T11:59:00Z",
        "expires_at": "2026-12-08T12:30:00Z", "key_id": "test-key",
    }
    approval["signature"] = base64.b64encode(
        private.sign(canonical_payload({**approval, "signature": ""}))
    ).decode("ascii")
    return approval, {"test-key": base64.b64encode(public).decode("ascii")}


def test_valid_ed25519_approval_is_accepted():
    approval, keys = signed_approval()
    assert verify_ed25519_approval(approval, TASK, keys, now=NOW) is True
    assert build_ed25519_verifier(keys, clock=lambda: NOW)(approval, TASK) is True


def test_signature_tampering_and_unknown_key_are_rejected():
    approval, keys = signed_approval()
    tampered = {**approval, "task_id": "other-task"}
    with pytest.raises(ApprovalVerificationError):
        verify_ed25519_approval(tampered, TASK, keys, now=NOW)
    with pytest.raises(ApprovalVerificationError, match="approval_key_untrusted"):
        verify_ed25519_approval(approval, TASK, {}, now=NOW)


def test_expired_or_overlong_approval_is_rejected():
    approval, keys = signed_approval()
    expired = {**approval, "expires_at": "2026-12-08T11:59:59Z"}
    with pytest.raises(ApprovalVerificationError, match="approval_expired_or_ttl_invalid"):
        verify_ed25519_approval(expired, TASK, keys, now=NOW)
    too_long = {**approval, "expires_at": "2026-12-08T13:30:00Z"}
    with pytest.raises(ApprovalVerificationError, match="approval_expired_or_ttl_invalid"):
        verify_ed25519_approval(too_long, TASK, keys, now=NOW)


def test_non_test_scope_and_mismatched_task_are_rejected():
    approval, keys = signed_approval()
    outside = {**approval, "allowed_paths": ["scripts/worker.py"]}
    with pytest.raises(ApprovalVerificationError, match="test_scope_only"):
        verify_ed25519_approval(outside, {**TASK, "allowed_paths": ["scripts/worker.py"]}, keys, now=NOW)
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(approval, {**TASK, "task_id": "other"}, keys, now=NOW)


def test_instruction_digest_mismatch_is_rejected():
    approval, keys = signed_approval()
    altered_task = {**TASK, "instruction_sha256": "d" * 64}
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(approval, altered_task, keys, now=NOW)


def test_malformed_signature_is_rejected():
    approval, keys = signed_approval()
    with pytest.raises(ApprovalVerificationError, match="approval_signature_invalid"):
        verify_ed25519_approval({**approval, "signature": "not-base64"}, TASK, keys, now=NOW)


def test_retry_source_and_authorization_identity_are_signature_bound():
    approval, keys = signed_approval()
    retry_task = {
        **TASK,
        "logical_task_id": "logical-task",
        "source_task_id": "failed-attempt",
        "retry_authorization_id": "retry-auth-1",
        "source_evidence_sha256": "e" * 64,
    }
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    from scripts.orca_task_approval_signer import build_signed_task_approval
    approval = build_signed_task_approval(
        retry_task, private, key_id="retry-key", now=NOW,
    )
    retry_keys = {"retry-key": base64.b64encode(public).decode("ascii")}
    assert verify_ed25519_approval(approval, retry_task, retry_keys, now=NOW) is True
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(
            approval, {**retry_task, "source_task_id": "different-source"},
            retry_keys, now=NOW,
        )
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(
            approval, {**retry_task, "retry_authorization_id": "different-auth"},
            retry_keys, now=NOW,
        )
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(
            approval, {**retry_task, "source_evidence_sha256": "f" * 64},
            retry_keys, now=NOW,
        )



def test_source_evidence_digest_is_cryptographically_signed_end_to_end():
    from scripts.orca_task_approval_signer import build_signed_task_approval

    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    retry_task = {
        **TASK,
        "logical_task_id": "logical-task",
        "source_task_id": "failed-attempt",
        "retry_authorization_id": "retry-auth-1",
        "source_evidence_sha256": "e" * 64,
    }
    approval = build_signed_task_approval(
        retry_task, private, key_id="retry-key", now=NOW,
    )
    keys = {"retry-key": base64.b64encode(public).decode("ascii")}

    assert verify_ed25519_approval(approval, retry_task, keys, now=NOW) is True

    # Change both the signed field and the task descriptor so scope validation
    # passes; the original signature must still fail cryptographic verification.
    altered_digest = "f" * 64
    altered_approval = {**approval, "source_evidence_sha256": altered_digest}
    altered_task = {**retry_task, "source_evidence_sha256": altered_digest}
    with pytest.raises(ApprovalVerificationError, match="approval_signature_invalid"):
        verify_ed25519_approval(
            altered_approval, altered_task, keys, now=NOW,
        )
