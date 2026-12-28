import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_recovery_attestations import (
    RecoveryAttestationError,
    _RECEIPT_FIELDS,
    _RETRY_FIELDS,
    verify_recovery_retry_authorization,
    verify_signed_worker_receipt,
)


NOW = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
EXPECTED = {
    "repository": "nonkun12/line-bot",
    "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
    "source_run_id": "700001",
    "source_run_attempt": 2,
    "task_id": "task-1",
    "lease_id": "lease-1",
    "base_sha": "a" * 40,
    "instruction_sha256": "b" * 64,
    "allowed_paths": ["tests/test_orca_queue_engine.py"],
}


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private, {"test-key": base64.b64encode(public).decode("ascii")}


def _signed(fields, private, **overrides):
    row = {
        "schema_version": 1,
        "repository": EXPECTED["repository"],
        "workflow": EXPECTED["workflow"],
        "source_run_id": EXPECTED["source_run_id"],
        "source_run_attempt": EXPECTED["source_run_attempt"],
        "task_id": EXPECTED["task_id"],
        "lease_id": EXPECTED["lease_id"],
        "base_sha": EXPECTED["base_sha"],
        "instruction_sha256": EXPECTED["instruction_sha256"],
        "allowed_paths": list(EXPECTED["allowed_paths"]),
        "result_status": "failed",
        "evidence_sha256": "c" * 64,
        "issued_at": "2026-12-28T00:59:00Z",
        "expires_at": "2026-12-28T01:10:00Z",
        "key_id": "test-key",
        "nonce": "d" * 32,
        "reason_code": "worker_failure_receipt",
        "approval_id": "approval-1",
        "failed_receipt_sha256": "c" * 64,
        "proposed_retry_attempt": 2,
        "action": "RETRY",
    }
    row.update(overrides)
    unsigned = {key: row[key] for key in fields}
    import json
    payload = json.dumps(
        unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return {**unsigned, "signature": base64.b64encode(private.sign(payload)).decode("ascii")}


def test_signed_worker_receipt_verifies_exact_identity():
    private, keys = _keypair()
    receipt = _signed(_RECEIPT_FIELDS, private)
    assert verify_signed_worker_receipt(receipt, keys, expected=EXPECTED, now=NOW)


def test_worker_receipt_rejects_tamper_unknown_key_and_wrong_identity():
    private, keys = _keypair()
    receipt = _signed(_RECEIPT_FIELDS, private)
    with pytest.raises(RecoveryAttestationError, match="attestation_signature_invalid"):
        verify_signed_worker_receipt({**receipt, "evidence_sha256": "e" * 64},
                                      keys, expected=EXPECTED, now=NOW)
    with pytest.raises(RecoveryAttestationError, match="attestation_key_untrusted"):
        verify_signed_worker_receipt(receipt, {}, expected=EXPECTED, now=NOW)
    with pytest.raises(RecoveryAttestationError, match="receipt_identity_mismatch"):
        verify_signed_worker_receipt(receipt, keys,
                                     expected={**EXPECTED, "source_run_id": "700002"},
                                     now=NOW)


def test_worker_receipt_rejects_expired_timezone_less_and_invalid_path():
    private, keys = _keypair()
    expired = _signed(_RECEIPT_FIELDS, private, expires_at="2026-12-28T00:59:30Z")
    with pytest.raises(RecoveryAttestationError, match="attestation_expired_or_ttl_invalid"):
        verify_signed_worker_receipt(expired, keys, expected=EXPECTED, now=NOW)
    no_timezone = _signed(_RECEIPT_FIELDS, private, issued_at="2026-12-28T00:59:00")
    with pytest.raises(RecoveryAttestationError, match="issued_at_timezone_missing"):
        verify_signed_worker_receipt(no_timezone, keys, expected=EXPECTED, now=NOW)
    unsafe = _signed(_RECEIPT_FIELDS, private, allowed_paths=["scripts/run.py"])
    unsafe_expected = {**EXPECTED, "allowed_paths": ["scripts/run.py"]}
    with pytest.raises(RecoveryAttestationError, match="attestation_path_scope_invalid"):
        verify_signed_worker_receipt(unsafe, keys, expected=unsafe_expected, now=NOW)


def _retry_expected():
    return {
        "repository": EXPECTED["repository"],
        "workflow": EXPECTED["workflow"],
        "source_run_id": EXPECTED["source_run_id"],
        "source_run_attempt": EXPECTED["source_run_attempt"],
        "task_id": EXPECTED["task_id"],
        "failed_receipt_sha256": "c" * 64,
        "proposed_retry_attempt": 2,
        "base_sha": EXPECTED["base_sha"],
        "allowed_paths": list(EXPECTED["allowed_paths"]),
    }


def test_human_signed_retry_authorization_verifies_exact_scope():
    private, keys = _keypair()
    approval = _signed(_RETRY_FIELDS, private)
    assert verify_recovery_retry_authorization(
        approval, keys, expected=_retry_expected(), now=NOW
    )


def test_retry_approval_rejects_wrong_scope_action_and_replayable_expiry():
    private, keys = _keypair()
    approval = _signed(_RETRY_FIELDS, private)
    with pytest.raises(RecoveryAttestationError, match="retry_approval_scope_mismatch"):
        verify_recovery_retry_authorization(
            approval, keys, expected={**_retry_expected(), "task_id": "task-2"}, now=NOW
        )
    wrong_action = _signed(_RETRY_FIELDS, private, action="RESUME")
    with pytest.raises(RecoveryAttestationError, match="retry_approval_action_invalid"):
        verify_recovery_retry_authorization(
            wrong_action, keys, expected=_retry_expected(), now=NOW
        )
    expired = _signed(_RETRY_FIELDS, private, expires_at="2026-12-28T00:59:30Z")
    with pytest.raises(RecoveryAttestationError, match="attestation_expired_or_ttl_invalid"):
        verify_recovery_retry_authorization(
            expired, keys, expected=_retry_expected(), now=NOW
        )


def test_worker_receipt_rejects_non_allowlisted_reason_code():
    private, keys = _keypair()
    unsafe = _signed(_RECEIPT_FIELDS, private, reason_code="raw_exception_text")
    with pytest.raises(RecoveryAttestationError, match="receipt_reason_code_invalid"):
        verify_signed_worker_receipt(unsafe, keys, expected=EXPECTED, now=NOW)
