from __future__ import annotations

from pathlib import Path

import pytest

from scripts.orca_completion_attestation import (
    OrcaCompletionAttestationVerifier,
    build_orca_completion_attestation_verifier,
)
from scripts.trusted_receipt_attestation import TrustedAttestationError


def test_builder_fails_closed_when_production_configuration_is_missing():
    with pytest.raises(TrustedAttestationError, match="configuration_missing"):
        build_orca_completion_attestation_verifier({})


def test_verifier_rejects_missing_persisted_nonce_before_reading_evidence(tmp_path: Path):
    verifier = OrcaCompletionAttestationVerifier.__new__(OrcaCompletionAttestationVerifier)
    verifier.root = tmp_path
    verifier.repository = "nonkun12/line-bot"
    verifier.workflow_path = ".github/workflows/orca-trusted-receipt-attestor.yml"

    task = {
        "task_id": "task-a",
        "logical_task_id": "logical-a",
        "base_sha": "a" * 40,
    }
    lease = {"task_id": "task-a", "lease_id": "lease-a", "owner": "worker-a",
             "run_id": "run-a", "expires_at": "later"}
    task["orca_lease"] = {"lease_id": "lease-a", "owner": "worker-a",
                          "run_id": "run-a", "expires_at": "later"}

    with pytest.raises(TrustedAttestationError, match="run_nonce_missing_or_invalid"):
        verifier(task, lease, {"status": "completed"})


def test_verifier_rejects_cross_task_lease_identity(tmp_path: Path):
    verifier = OrcaCompletionAttestationVerifier.__new__(OrcaCompletionAttestationVerifier)
    verifier.root = tmp_path
    verifier.repository = "nonkun12/line-bot"
    verifier.workflow_path = ".github/workflows/orca-trusted-receipt-attestor.yml"

    task = {
        "task_id": "task-a",
        "logical_task_id": "logical-a",
        "run_nonce": "b" * 32,
        "base_sha": "a" * 40,
    }
    lease = {"task_id": "task-b", "lease_id": "lease-a", "owner": "worker-a", "run_nonce": "b" * 32}
    task["orca_lease"] = {"lease_id": "lease-a", "owner": "worker-a", "run_id": "run-a",
                          "run_nonce": "b" * 32, "expires_at": "later"}

    with pytest.raises(TrustedAttestationError, match="lease_task_mismatch"):
        verifier(task, lease, {"status": "completed"})


def test_verifier_requires_task_evidence_directory(tmp_path: Path):
    verifier = OrcaCompletionAttestationVerifier.__new__(OrcaCompletionAttestationVerifier)
    verifier.root = tmp_path
    verifier.repository = "nonkun12/line-bot"
    verifier.workflow_path = ".github/workflows/orca-trusted-receipt-attestor.yml"

    task = {
        "task_id": "task-a",
        "logical_task_id": "logical-a",
        "run_nonce": "b" * 32,
        "base_sha": "a" * 40,
    }
    lease = {"task_id": "task-a", "lease_id": "lease-a", "owner": "worker-a", "run_nonce": "b" * 32,
             "run_id": "run-a", "expires_at": "later"}
    task["orca_lease"] = {"lease_id": "lease-a", "owner": "worker-a", "run_id": "run-a",
                          "run_nonce": "b" * 32, "expires_at": "later"}

    with pytest.raises((FileNotFoundError, TrustedAttestationError)):
        verifier(task, lease, {"status": "completed"})
