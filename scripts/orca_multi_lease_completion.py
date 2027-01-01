"""Fail-closed multi-lease review-pending completion transitions.

These pure transitions are intentionally separate from worker execution. Callers
must persist each returned state with GitHubMultiLeaseStateStore.commit() using
the exact ref SHA loaded with the input state.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Callable

from scripts.orca_multi_lease_queue import (
    MultiLeaseError,
    _bound_lease,
    _cas,
    _iso,
    _time,
    validate_state,
)


_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")


def _canonical_digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _required_text(value: Any, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MultiLeaseError(code)
    return value


def record_review_pending(
    state: dict[str, Any],
    *,
    expected_revision: int,
    lease_id: str,
    owner: str,
    run_id: str,
    base_sha: str,
    evidence: dict[str, Any],
    now=None,
) -> dict[str, Any]:
    """Release a worker lease while durably retaining exact REA review evidence."""
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(evidence, dict):
        raise MultiLeaseError("review_evidence_invalid")

    required = (
        "repository", "logical_task_id", "produced_sha", "run_nonce",
        "source_run_id", "source_attempt", "verification_run_id",
        "verification_attempt", "candidate_evidence_sha256",
        "verification_evidence_sha256",
    )
    if any(key not in evidence for key in required):
        raise MultiLeaseError("review_evidence_fields_missing")
    for key in ("repository", "logical_task_id", "source_run_id", "verification_run_id"):
        _required_text(evidence.get(key), "review_evidence_" + key + "_invalid")
    if not _SHA40.fullmatch(str(evidence.get("produced_sha", ""))):
        raise MultiLeaseError("review_evidence_produced_sha_invalid")
    if not _NONCE.fullmatch(str(evidence.get("run_nonce", ""))):
        raise MultiLeaseError("review_evidence_nonce_invalid")
    for key in ("source_attempt", "verification_attempt"):
        if type(evidence.get(key)) is not int or evidence[key] < 1:
            raise MultiLeaseError("review_evidence_attempt_invalid")
    for key in ("candidate_evidence_sha256", "verification_evidence_sha256"):
        if not _SHA256.fullmatch(str(evidence.get(key, ""))):
            raise MultiLeaseError("review_evidence_digest_invalid")

    lease, task = _bound_lease(
        result, lease_id, owner=owner, run_id=run_id,
        base_sha=base_sha, current=current,
    )
    logical_task_id = task.get("logical_task_id", task.get("task_id"))
    if evidence["logical_task_id"] != logical_task_id:
        raise MultiLeaseError("review_evidence_logical_task_mismatch")
    if evidence.get("source_sha", base_sha) != base_sha:
        raise MultiLeaseError("review_evidence_source_sha_mismatch")
    if task.get("status") != "leased":
        raise MultiLeaseError("review_pending_requires_active_lease")

    bound = {
        **copy.deepcopy(evidence),
        "task_id": task["task_id"],
        "logical_task_id": logical_task_id,
        "source_sha": base_sha,
        "lease_id": lease_id,
        "owner": owner,
        "run_id": run_id,
        "lease_attempt": lease["attempt"],
    }
    evidence_digest = _canonical_digest(bound)
    del result["leases"][lease_id]
    task["active_lease_id"] = None
    task["status"] = "review_pending"
    task["review_evidence_sha256"] = evidence_digest
    task["updated_at"] = _iso(current)
    result["results"].append({
        "lease_id": lease_id,
        "task_id": task["task_id"],
        "owner": owner,
        "run_id": run_id,
        "base_sha": base_sha,
        "status": "completed",
        "evidence_sha256": evidence_digest,
        "review_evidence": bound,
        "recorded_at": _iso(current),
    })
    result["revision"] += 1
    validate_state(result)
    return result


def complete_review_pending(
    state: dict[str, Any],
    *,
    expected_revision: int,
    repository: str,
    task_id: str,
    lease_id: str,
    attestation: dict[str, Any],
    attestation_verifier: Callable[[dict[str, Any], dict[str, Any]], Any],
    now=None,
) -> dict[str, Any]:
    """Move review_pending -> done only after exact Supervisor attestation verification.

    The consumed nonce and terminal task state are part of the same returned
    state and therefore must be committed together in one durable CAS operation.
    """
    current = _time(now)
    result = _cas(state, expected_revision)
    if not callable(attestation_verifier):
        raise MultiLeaseError("completion_attestation_verifier_required")
    if not isinstance(attestation, dict):
        raise MultiLeaseError("completion_attestation_invalid")

    task = next((row for row in result["tasks"] if row.get("task_id") == task_id), None)
    if task is None or task.get("status") != "review_pending" or task.get("active_lease_id") is not None:
        raise MultiLeaseError("task_not_review_pending")
    receipt = next((
        row for row in result["results"]
        if row.get("task_id") == task_id and row.get("lease_id") == lease_id
        and row.get("status") == "completed"
    ), None)
    if receipt is None or not isinstance(receipt.get("review_evidence"), dict):
        raise MultiLeaseError("review_evidence_not_persisted")
    evidence = receipt["review_evidence"]
    if _canonical_digest(evidence) != receipt.get("evidence_sha256"):
        raise MultiLeaseError("review_evidence_content_digest_mismatch")
    if (
        evidence.get("task_id") != task_id
        or evidence.get("lease_id") != lease_id
        or evidence.get("owner") != receipt.get("owner")
        or evidence.get("run_id") != receipt.get("run_id")
        or evidence.get("source_sha") != receipt.get("base_sha")
    ):
        raise MultiLeaseError("review_evidence_receipt_binding_mismatch")
    expected = {
        "repository": repository,
        "task_id": task_id,
        "logical_task_id": evidence["logical_task_id"],
        "source_sha": evidence["source_sha"],
        "produced_sha": evidence["produced_sha"],
        "run_nonce": evidence["run_nonce"],
        "lease_id": lease_id,
        "owner": receipt["owner"],
        "run_id": receipt["run_id"],
        "source_run_id": evidence["source_run_id"],
        "source_attempt": evidence["source_attempt"],
        "verification_run_id": evidence["verification_run_id"],
        "verification_attempt": evidence["verification_attempt"],
        "candidate_evidence_sha256": evidence["candidate_evidence_sha256"],
        "verification_evidence_sha256": evidence["verification_evidence_sha256"],
        "lease_attempt": evidence["lease_attempt"],
        "review_evidence_sha256": receipt["evidence_sha256"],
    }
    if evidence.get("repository") != repository:
        raise MultiLeaseError("completion_repository_mismatch")
    if task.get("base_sha") != expected["source_sha"]:
        raise MultiLeaseError("completion_source_sha_mismatch")
    if task.get("logical_task_id", task.get("task_id")) != expected["logical_task_id"]:
        raise MultiLeaseError("completion_logical_task_mismatch")
    if receipt.get("evidence_sha256") != task.get("review_evidence_sha256"):
        raise MultiLeaseError("review_evidence_digest_binding_mismatch")
    if any(attestation.get(key) != value for key, value in expected.items()):
        raise MultiLeaseError("completion_attestation_binding_mismatch")

    consumed = result.setdefault("consumed_completion_nonces", [])
    if (not isinstance(consumed, list)
            or any(not isinstance(item, str) or not _NONCE.fullmatch(item) for item in consumed)
            or len(consumed) != len(set(consumed))):
        raise MultiLeaseError("consumed_completion_nonces_invalid")
    nonce = expected["run_nonce"]
    if nonce in consumed:
        raise MultiLeaseError("completion_nonce_replayed")
    try:
        verified = attestation_verifier(copy.deepcopy(attestation), copy.deepcopy(expected))
    except Exception:
        raise MultiLeaseError("completion_attestation_verification_failed") from None
    if verified is not True:
        raise MultiLeaseError("completion_attestation_not_verified")

    completion_digest = _canonical_digest(attestation)
    consumed.append(nonce)
    receipts = result.setdefault("completion_receipts", [])
    if not isinstance(receipts, list):
        raise MultiLeaseError("completion_receipts_invalid")
    receipts.append({
        "task_id": task_id,
        "lease_id": lease_id,
        "run_nonce": nonce,
        "attestation_sha256": completion_digest,
        "completed_at": _iso(current),
    })
    task["status"] = "done"
    task["completion_attestation_sha256"] = completion_digest
    task["updated_at"] = _iso(current)
    result["revision"] += 1
    validate_state(result)
    return result
