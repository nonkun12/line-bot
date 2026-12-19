"""Trusted supervisor envelope construction; this code must run outside worker sandbox."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from scripts.trusted_receipt_attestation import (
    TrustedAttestationError,
    canonical_json_bytes,
)


_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")


def sha256_bytes(value: bytes) -> str:
    if not isinstance(value, bytes) or not value:
        raise TrustedAttestationError("supervisor_observed_bytes_missing")
    return hashlib.sha256(value).hexdigest()

def _strict_json_object(value: bytes, label: str) -> dict[str, Any]:
    def reject_duplicates(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise TrustedAttestationError("supervisor_duplicate_json_key:" + label)
            result[key] = item
        return result
    try:
        parsed = json.loads(value.decode("utf-8"), object_pairs_hook=reject_duplicates)
    except TrustedAttestationError:
        raise
    except (UnicodeError, json.JSONDecodeError):
        raise TrustedAttestationError("supervisor_observation_json_invalid:" + label) from None
    if not isinstance(parsed, dict):
        raise TrustedAttestationError("supervisor_observation_not_object:" + label)
    return parsed


def create_supervisor_envelope(
    *,
    repository: str,
    workflow_path: str,
    workflow_ref: str,
    source_sha: str,
    run_id: int,
    run_attempt: int,
    task_id: str,
    logical_task_id: str,
    lease_id: str,
    owner: str,
    run_nonce: str,
    worker_exit_code: int,
    worker_timed_out: bool,
    worker_result_bytes: bytes,
    worker_receipt_bytes: bytes,
    rea_evidence_bytes: bytes,
    recovery_decision_bytes: bytes,
    approval_bytes: bytes,
    now: datetime | None = None,
) -> bytes:
    """Create evidence only from the supervisor's direct observations.

    The caller must execute this outside the worker sandbox, pass raw bytes
    captured from the worker process/transport, and derive lease/approval/REA/
    Recovery AI identities from trusted stores rather than worker claims.
    """
    if workflow_ref != "refs/heads/main":
        raise TrustedAttestationError("supervisor_source_not_protected_main")
    if not isinstance(repository, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository
    ):
        raise TrustedAttestationError("supervisor_repository_invalid")
    if not isinstance(workflow_path, str) or not workflow_path.startswith(
        ".github/workflows/"
    ) or ".." in workflow_path.split("/"):
        raise TrustedAttestationError("supervisor_workflow_path_invalid")
    if not isinstance(source_sha, str) or not _SHA40.fullmatch(source_sha):
        raise TrustedAttestationError("supervisor_source_sha_invalid")
    if type(run_id) is not int or run_id <= 0:
        raise TrustedAttestationError("supervisor_run_id_invalid")
    if type(run_attempt) is not int or run_attempt <= 0:
        raise TrustedAttestationError("supervisor_run_attempt_invalid")
    for key, value in {
        "task_id": task_id, "logical_task_id": logical_task_id,
        "lease_id": lease_id, "owner": owner,
    }.items():
        if not isinstance(value, str) or not value.strip():
            raise TrustedAttestationError("supervisor_identity_invalid:" + key)
    if not isinstance(run_nonce, str) or not _NONCE.fullmatch(run_nonce):
        raise TrustedAttestationError("supervisor_nonce_invalid")
    if worker_timed_out is not False:
        raise TrustedAttestationError("supervisor_worker_timed_out")
    if type(worker_exit_code) is not int or worker_exit_code != 0:
        raise TrustedAttestationError("supervisor_worker_exit_not_zero")
    # Reject absent raw evidence distinctly before parsing or hashing it.
    for label, raw in (
        ("worker_result", worker_result_bytes),
        ("worker_receipt", worker_receipt_bytes),
        ("rea_evidence", rea_evidence_bytes),
        ("recovery_decision", recovery_decision_bytes),
        ("approval", approval_bytes),
    ):
        if not isinstance(raw, bytes) or not raw:
            raise TrustedAttestationError("supervisor_observed_bytes_missing:" + label)

    observed_result = _strict_json_object(worker_result_bytes, "worker_result")
    observed_receipt = _strict_json_object(worker_receipt_bytes, "worker_receipt")
    rea = _strict_json_object(rea_evidence_bytes, "rea_evidence")
    recovery = _strict_json_object(recovery_decision_bytes, "recovery_decision")
    approval = _strict_json_object(approval_bytes, "approval")

    identity = {
        "task_id": task_id,
        "logical_task_id": logical_task_id,
        "lease_id": lease_id,
        "owner": owner,
        "run_nonce": run_nonce,
        "source_sha": source_sha,
    }

    def require_identity(value: dict[str, Any], label: str) -> None:
        if any(value.get(key) != expected for key, expected in identity.items()):
            raise TrustedAttestationError("supervisor_" + label + "_identity_mismatch")

    observed_lease = observed_result.get("orca_lease")
    if (
        observed_result.get("task_id") != task_id
        or observed_result.get("run_nonce") != run_nonce
        or observed_result.get("base_sha") != source_sha
        or not isinstance(observed_lease, dict)
        or observed_lease.get("lease_id") != lease_id
        or observed_lease.get("owner") != owner
    ):
        raise TrustedAttestationError("supervisor_worker_result_identity_mismatch")
    if (
        observed_receipt.get("task_id") != task_id
        or observed_receipt.get("base_sha") != source_sha
        or observed_receipt.get("result") != observed_result
    ):
        raise TrustedAttestationError("supervisor_worker_receipt_identity_mismatch")

    # Hashing opaque JSON is not validation. Every authority-bearing input must
    # carry the same supervisor-derived identity before it can enter the envelope.
    require_identity(rea, "rea")
    if rea.get("gate") != "PASS" or any(rea.get(key) is not False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "merge_deploy_authorized",
    )):
        raise TrustedAttestationError("supervisor_rea_not_completion_eligible")

    require_identity(recovery, "recovery")
    if (
        recovery.get("decision") != "ALLOW_COMPLETION"
        or recovery.get("status") != "CLEAR"
        or recovery.get("held") is not False
        or recovery.get("resume_requires_review") is not False
    ):
        raise TrustedAttestationError("supervisor_recovery_not_completion_eligible")

    require_identity(approval, "approval")
    consumption = approval.get("consumption")
    if (
        approval.get("gate") != "PASS"
        or approval.get("scope") != "execution"
        or approval.get("execution_authorized") is not True
        or not isinstance(consumption, dict)
        or consumption.get("gate") != "PASS"
        or consumption.get("reason_code") != "approval_consumed_once"
        or consumption.get("marker_sha") != source_sha
    ):
        raise TrustedAttestationError("supervisor_approval_not_consumed_or_not_bound")

    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise TrustedAttestationError("supervisor_time_must_be_aware")
    issued = instant.astimezone(timezone.utc).replace(microsecond=0)
    envelope = {
        "schema_version": 1,
        "repository": repository,
        "workflow_path": workflow_path,
        "workflow_ref": workflow_ref,
        "source_sha": source_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "task_id": task_id,
        "logical_task_id": logical_task_id,
        "lease_id": lease_id,
        "owner": owner,
        "run_nonce": run_nonce,
        "result_sha256": sha256_bytes(worker_result_bytes),
        "receipt_sha256": sha256_bytes(worker_receipt_bytes),
        "rea_sha256": sha256_bytes(rea_evidence_bytes),
        "recovery_decision_sha256": sha256_bytes(recovery_decision_bytes),
        "approval_sha256": sha256_bytes(approval_bytes),
        "issued_at": issued.isoformat().replace("+00:00", "Z"),
        "expires_at": (issued + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
    }
    return canonical_json_bytes(envelope)


def new_supervisor_nonce() -> str:
    """Generate a 128-bit nonce before dispatch and bind it into the worker task."""
    return secrets.token_hex(16)
