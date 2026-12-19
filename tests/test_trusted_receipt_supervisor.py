from datetime import datetime, timezone

import pytest

from scripts.trusted_receipt_attestation import parse_envelope, TrustedAttestationError
from scripts.trusted_receipt_supervisor import create_supervisor_envelope, new_supervisor_nonce


NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def kwargs():
    return {
        "repository": "nonkun12/line-bot",
        "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
        "workflow_ref": "refs/heads/main",
        "source_sha": "a" * 40,
        "run_id": 123456,
        "run_attempt": 2,
        "task_id": "task-1",
        "logical_task_id": "logical-1",
        "lease_id": "lease-1",
        "owner": "supervisor",
        "run_nonce": "b" * 32,
        "worker_exit_code": 0,
        "worker_timed_out": False,
        "worker_result_bytes": b'{"status":"PASS"}',
        "worker_receipt_bytes": b'{"receipt":"exact"}',
        "rea_evidence_bytes": b'{"rea":"PASS"}',
        "recovery_decision_bytes": b'{"action":"ALLOW"}',
        "approval_bytes": b'{"approval":"task-bound"}',
        "now": NOW,
    }


def test_supervisor_binds_exact_observed_bytes_and_run_identity():
    raw = create_supervisor_envelope(**kwargs())
    envelope = parse_envelope(raw)
    assert envelope["run_id"] == 123456
    assert envelope["run_attempt"] == 2
    assert envelope["task_id"] == "task-1"
    assert envelope["workflow_ref"] == "refs/heads/main"
    assert envelope["expires_at"] == "2026-12-19T12:10:00Z"
    assert len(envelope["result_sha256"]) == 64
    assert len(envelope["receipt_sha256"]) == 64


@pytest.mark.parametrize("change,reason", [
    ({"workflow_ref": "refs/heads/feature"}, "supervisor_source_not_protected_main"),
    ({"worker_exit_code": 1}, "supervisor_worker_exit_not_zero"),
    ({"worker_timed_out": True}, "supervisor_worker_timed_out"),
    ({"run_attempt": 0}, "supervisor_run_attempt_invalid"),
    ({"run_nonce": "bad"}, "supervisor_nonce_invalid"),
    ({"source_sha": "bad"}, "supervisor_source_sha_invalid"),
    ({"worker_result_bytes": b""}, "supervisor_observed_bytes_missing"),
])
def test_supervisor_refuses_untrusted_or_incomplete_observations(change, reason):
    values = kwargs()
    values.update(change)
    with pytest.raises(TrustedAttestationError, match=reason):
        create_supervisor_envelope(**values)


def test_nonce_is_128_bit_hex_and_fresh():
    first = new_supervisor_nonce()
    second = new_supervisor_nonce()
    assert len(first) == 32
    assert first != second
    assert all(ch in "0123456789abcdef" for ch in first)
