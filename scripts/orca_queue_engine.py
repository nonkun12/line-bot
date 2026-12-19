"""Deterministic Orca queue state machine.

This module only transforms a supplied state document. It performs no network
I/O, persistence, process execution, patch application, or deployment. Admission
requires an injected approval verifier; callers must provide a real signature
and policy verifier before connecting this engine to a durable queue.
"""
from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


class QueueTransitionError(ValueError):
    """A fail-closed queue transition rejection."""


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise QueueTransitionError("naive_timestamp_rejected")
    return current.astimezone(timezone.utc)


def _parse_time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise QueueTransitionError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise QueueTransitionError(f"{field}_invalid") from None
    if parsed.tzinfo is None:
        raise QueueTransitionError(f"{field}_timezone_missing")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_state(state: Any) -> dict:
    if not isinstance(state, dict) or type(state.get("schema_version")) is not int or state["schema_version"] != 1:
        raise QueueTransitionError("queue_state_invalid")
    if type(state.get("revision")) is not int or state["revision"] < 0:
        raise QueueTransitionError("queue_revision_invalid")
    if type(state.get("global_hold")) is not bool or type(state.get("emergency_stop")) is not bool:
        raise QueueTransitionError("queue_safety_flags_invalid")
    if not isinstance(state.get("tasks"), list):
        raise QueueTransitionError("queue_tasks_invalid")
    if not isinstance(state.get("consumed_approval_ids"), list):
        raise QueueTransitionError("consumed_approval_ids_invalid")
    if not (state.get("active_lease") is None or isinstance(state.get("active_lease"), dict)):
        raise QueueTransitionError("active_lease_invalid")
    ids = set()
    claimed = []
    for task in state["tasks"]:
        if not isinstance(task, dict):
            raise QueueTransitionError("queue_task_invalid")
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip() or task_id in ids:
            raise QueueTransitionError("queue_task_identity_invalid")
        ids.add(task_id)
        logical_task_id = task.get("logical_task_id", task_id)
        if not isinstance(logical_task_id, str) or not logical_task_id.strip():
            raise QueueTransitionError("queue_task_logical_identity_invalid")
        if task.get("status") not in {"queued", "claimed", "review_pending", "done", "failed"}:
            raise QueueTransitionError("queue_task_status_invalid")
        if task.get("status") == "done" and isinstance(task.get("review_evidence"), dict):
            completion_digest = task.get("completion_attestation_sha256")
            completed_at = task.get("completed_at")
            if (not isinstance(completion_digest, str) or len(completion_digest) != 64
                    or any(char not in "0123456789abcdef" for char in completion_digest)):
                raise QueueTransitionError("done_completion_attestation_digest_invalid")
            _parse_time(completed_at, "completion_timestamp")
            completion_nonce = task["review_evidence"].get("run_nonce")
            if not isinstance(completion_nonce, str) or completion_nonce not in state.get("consumed_completion_nonces", []):
                raise QueueTransitionError("done_completion_nonce_not_consumed")
        if task.get("status") == "review_pending":
            evidence = task.get("review_evidence")
            if not isinstance(evidence, dict):
                raise QueueTransitionError("review_pending_evidence_missing")
            if (
                evidence.get("schema_version") != 1
                or evidence.get("status") != "VERIFIED_PENDING_REVIEW"
                or evidence.get("task_id") != task_id
                or evidence.get("base_sha") != task.get("base_sha")
                or not isinstance(evidence.get("produced_sha"), str)
                or len(evidence["produced_sha"]) != 40
                or any(c not in "0123456789abcdef" for c in evidence["produced_sha"])
                or not isinstance(evidence.get("run_nonce"), str)
                or len(evidence["run_nonce"]) != 32
                or any(c not in "0123456789abcdef" for c in evidence["run_nonce"])
                or type(evidence.get("source_run_id")) is not int
                or evidence["source_run_id"] <= 0
                or type(evidence.get("source_run_attempt")) is not int
                or evidence["source_run_attempt"] <= 0
                or type(evidence.get("verification_run_id")) is not int
                or evidence["verification_run_id"] <= 0
                or type(evidence.get("verification_run_attempt")) is not int
                or evidence["verification_run_attempt"] <= 0
                or evidence.get("candidate_branch") != "rea-candidate/" + str(evidence.get("source_run_id"))
                or not all(
                    isinstance(evidence.get(key), str)
                    and len(evidence[key]) == 64
                    and all(ch in "0123456789abcdef" for ch in evidence[key])
                    for key in ("candidate_evidence_sha256", "receipt_sha256")
                )
                or not isinstance(evidence.get("lease_id"), str)
                or len(evidence["lease_id"]) != 64
                or any(ch not in "0123456789abcdef" for ch in evidence["lease_id"])
                or not isinstance(evidence.get("lease_owner"), str)
                or not evidence["lease_owner"]
                or not isinstance(evidence.get("lease_run_id"), str)
                or not evidence["lease_run_id"]
                or not isinstance(evidence.get("lease_expires_at"), str)
                or evidence.get("human_review_required") is not True
                or evidence.get("completion_authorized") is not False
                or any(evidence.get(key) is not False for key in (
                    "execution_authorized", "patch_authorized",
                    "hold_clear_authorized", "recovery_ai_resume_authorized",
                    "merge_deploy_authorized",
                ))
            ):
                raise QueueTransitionError("review_pending_evidence_invalid")
        attempts = task.get("attempts")
        max_attempts = task.get("max_attempts")
        if type(attempts) is not int or attempts < 0 or type(max_attempts) is not int or not 1 <= max_attempts <= 3 or attempts > max_attempts:
            raise QueueTransitionError("queue_task_attempts_invalid")
        approval_id = task.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id:
            raise QueueTransitionError("queue_task_approval_invalid")
        approval = task.get("approval")
        if not isinstance(approval, dict) or approval.get("approval_id") != approval_id:
            raise QueueTransitionError("queue_task_signed_approval_missing")
        instruction_sha256 = task.get("instruction_sha256")
        if (not isinstance(instruction_sha256, str) or len(instruction_sha256) != 64
                or any(char not in "0123456789abcdef" for char in instruction_sha256)):
            raise QueueTransitionError("queue_task_instruction_digest_invalid")
        if task["status"] == "claimed":
            claimed.append(task_id)
    lease = state["active_lease"]
    if len(claimed) > 1 or ((lease is None) != (len(claimed) == 0)):
        raise QueueTransitionError("active_lease_mismatch")
    if lease is not None:
        if lease.get("task_id") not in claimed:
            raise QueueTransitionError("active_lease_mismatch")
        if not all(isinstance(lease.get(k), str) and lease[k] for k in ("owner", "run_id", "expires_at")):
            raise QueueTransitionError("active_lease_fields_invalid")
        lease_id = lease.get("lease_id")
        if lease_id is not None and (
            not isinstance(lease_id, str)
            or len(lease_id) != 64
            or any(char not in "0123456789abcdef" for char in lease_id)
        ):
            raise QueueTransitionError("active_lease_id_invalid")
        _parse_time(lease["expires_at"], "lease_expiry")
    consumed = state["consumed_approval_ids"]
    if not all(isinstance(item, str) and item for item in consumed):
        raise QueueTransitionError("consumed_approval_id_invalid")
    if len(consumed) != len(set(consumed)):
        raise QueueTransitionError("duplicate_consumed_approval_id")
    completion_nonces = state.get("consumed_completion_nonces", [])
    if (not isinstance(completion_nonces, list)
            or not all(isinstance(item, str) and item for item in completion_nonces)
            or len(completion_nonces) != len(set(completion_nonces))):
        raise QueueTransitionError("consumed_completion_nonces_invalid")
    return state


def _copy_open_state(state: dict, now: datetime) -> dict:
    validate_state(state)
    if state["global_hold"]:
        raise QueueTransitionError("global_hold_active")
    if state["emergency_stop"]:
        raise QueueTransitionError("emergency_stop_active")
    result = copy.deepcopy(state)
    return result


def enqueue(
    state: dict,
    task: dict,
    approval: dict,
    *,
    approval_verifier: Callable[[dict, dict], bool],
    now: datetime | None = None,
) -> dict:
    current = _now(now)
    result = _copy_open_state(state, current)
    if not isinstance(task, dict) or not isinstance(approval, dict) or not callable(approval_verifier):
        raise QueueTransitionError("admission_input_invalid")
    task_id = task.get("task_id")
    approval_id = approval.get("approval_id")
    base_sha = task.get("base_sha")
    paths = task.get("allowed_paths")
    instruction_sha256 = task.get("instruction_sha256")
    if not isinstance(task_id, str) or not task_id.strip():
        raise QueueTransitionError("task_id_invalid")
    if any(item.get("task_id") == task_id for item in result["tasks"]):
        raise QueueTransitionError("duplicate_task_id")
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise QueueTransitionError("approval_id_invalid")
    if approval_id in result["consumed_approval_ids"]:
        raise QueueTransitionError("approval_replay_rejected")
    if not isinstance(base_sha, str) or len(base_sha) != 40 or any(c not in "0123456789abcdef" for c in base_sha):
        raise QueueTransitionError("base_sha_invalid")
    if not isinstance(paths, list) or not paths:
        raise QueueTransitionError("allowed_paths_invalid")
    for path in paths:
        if not isinstance(path, str) or not path.startswith("tests/") or ".." in path.split("/") or "*" in path:
            raise QueueTransitionError("test_scope_only")
    if (not isinstance(instruction_sha256, str) or len(instruction_sha256) != 64
            or any(char not in "0123456789abcdef" for char in instruction_sha256)):
        raise QueueTransitionError("instruction_sha256_invalid")
    if (approval.get("task_id") != task_id or approval.get("base_sha") != base_sha
            or approval.get("allowed_paths") != paths
            or approval.get("instruction_sha256") != instruction_sha256):
        raise QueueTransitionError("approval_scope_mismatch")
    expiry = _parse_time(approval.get("expires_at"), "approval_expiry")
    if expiry <= current:
        raise QueueTransitionError("approval_expired")
    try:
        verified = approval_verifier(approval, task)
    except Exception:
        raise QueueTransitionError("approval_verification_failed") from None
    if verified is not True:
        raise QueueTransitionError("approval_verification_failed")
    max_attempts = task.get("max_attempts", 2)
    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise QueueTransitionError("max_attempts_invalid")
    result["tasks"].append({
        "task_id": task_id,
        "logical_task_id": task.get("logical_task_id", task_id),
        "status": "queued",
        "attempts": 0,
        "max_attempts": max_attempts,
        "approval_id": approval_id,
        "approval": copy.deepcopy(approval),
        "base_sha": base_sha,
        "allowed_paths": list(paths),
        "instruction_sha256": instruction_sha256,
        "created_at": _iso(current),
        "updated_at": _iso(current),
    })
    result["consumed_approval_ids"].append(approval_id)
    result["revision"] += 1
    validate_state(result)
    return result


def claim(
    state: dict,
    *,
    owner: str,
    run_id: str,
    lease_seconds: int = 2700,
    approval_verifier: Callable[[dict, dict], bool] | None = None,
    task_validator: Callable[[dict], bool] | None = None,
    now: datetime | None = None,
) -> tuple[dict, dict]:
    current = _now(now)
    result = _copy_open_state(state, current)
    if not isinstance(owner, str) or not owner.strip() or not isinstance(run_id, str) or not run_id.strip():
        raise QueueTransitionError("claim_identity_invalid")
    if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
        raise QueueTransitionError("lease_duration_invalid")
    # Recover an expired lease in the same state transition as the next claim.
    # This keeps the durable revision monotonic with one CAS write.
    lease = result["active_lease"]
    if lease is not None:
        if _parse_time(lease["expires_at"], "lease_expiry") > current:
            raise QueueTransitionError("active_lease_exists")
        expired_task = next(item for item in result["tasks"] if item["task_id"] == lease["task_id"])
        retry_allowed = (
            expired_task["attempts"] < expired_task["max_attempts"]
            and not result["global_hold"]
            and not result["emergency_stop"]
        )
        expired_task["status"] = "queued" if retry_allowed else "failed"
        expired_task["updated_at"] = _iso(current)
        result["active_lease"] = None
    task = next((item for item in result["tasks"] if item["status"] == "queued"), None)
    if task is None:
        raise QueueTransitionError("queue_empty")
    if task_validator is not None:
        if not callable(task_validator):
            raise QueueTransitionError("claim_task_validator_invalid")
        # The validator runs before attempts, lease, or durable state are changed.
        # Its exception is deliberately allowed to propagate to the caller.
        if task_validator(copy.deepcopy(task)) is not True:
            raise QueueTransitionError("claim_task_preflight_rejected")
    if not callable(approval_verifier):
        raise QueueTransitionError("claim_approval_verifier_required")
    approval = task.get("approval")
    verification_task = {
        "task_id": task.get("task_id"),
        "base_sha": task.get("base_sha"),
        "allowed_paths": task.get("allowed_paths"),
        "instruction_sha256": task.get("instruction_sha256"),
    }
    try:
        verified = approval_verifier(approval, verification_task)
    except Exception:
        raise QueueTransitionError("claim_approval_verification_failed") from None
    if verified is not True:
        raise QueueTransitionError("claim_approval_verification_failed")
    if approval.get("approval_id") != task.get("approval_id"):
        raise QueueTransitionError("claim_approval_identity_mismatch")
    task["status"] = "claimed"
    task["attempts"] += 1
    task["updated_at"] = _iso(current)
    expires_at = _iso(current + timedelta(seconds=lease_seconds))
    lease_id = hashlib.sha256(
        "\0".join((
            task["task_id"], owner, run_id, expires_at,
            str(task["attempts"]), task["base_sha"],
        )).encode("utf-8")
    ).hexdigest()
    lease = {
        "lease_id": lease_id,
        "task_id": task["task_id"],
        "owner": owner,
        "run_id": run_id,
        "expires_at": expires_at,
    }
    result["active_lease"] = lease
    result["revision"] += 1
    validate_state(result)
    return result, copy.deepcopy(task)


def _leased_task(state: dict, task_id: str, owner: str, run_id: str, current: datetime) -> dict:
    lease = state["active_lease"]
    if not isinstance(lease, dict) or lease.get("task_id") != task_id or lease.get("owner") != owner or lease.get("run_id") != run_id:
        raise QueueTransitionError("lease_owner_mismatch")
    if _parse_time(lease.get("expires_at"), "lease_expiry") <= current:
        raise QueueTransitionError("lease_expired")
    return next(item for item in state["tasks"] if item["task_id"] == task_id)


def complete(state: dict, *, task_id: str, owner: str, run_id: str, now: datetime | None = None) -> dict:
    current = _now(now)
    validate_state(state)
    result = copy.deepcopy(state)
    task = _leased_task(result, task_id, owner, run_id, current)
    task["status"] = "done"
    task["updated_at"] = _iso(current)
    result["active_lease"] = None
    result["revision"] += 1
    validate_state(result)
    return result


def mark_review_pending(
    state: dict,
    *,
    task_id: str,
    owner: str,
    run_id: str,
    evidence: dict,
    now: datetime | None = None,
) -> dict:
    """Release the exact active lease into a non-completed human-review state."""
    current = _now(now)
    validate_state(state)
    result = copy.deepcopy(state)
    task = _leased_task(result, task_id, owner, run_id, current)
    if not isinstance(evidence, dict):
        raise QueueTransitionError("review_pending_evidence_invalid")
    lease = result["active_lease"]
    lease_id = lease.get("lease_id")
    if not isinstance(lease_id, str) or len(lease_id) != 64 or any(char not in "0123456789abcdef" for char in lease_id):
        raise QueueTransitionError("review_pending_lease_identity_missing")
    bound = {
        **copy.deepcopy(evidence),
        "lease_id": lease_id,
        "schema_version": 1,
        "status": "VERIFIED_PENDING_REVIEW",
        "task_id": task_id,
        "logical_task_id": task.get("logical_task_id", task_id),
        "base_sha": task.get("base_sha"),
        "lease_owner": owner,
        "lease_run_id": run_id,
        "lease_expires_at": lease["expires_at"],
        "human_review_required": True,
        "completion_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    task["status"] = "review_pending"
    task["review_evidence"] = bound
    task["updated_at"] = _iso(current)
    result["active_lease"] = None
    result["revision"] += 1
    validate_state(result)
    return result


def fail(state: dict, *, task_id: str, owner: str, run_id: str, retryable: bool, now: datetime | None = None) -> dict:
    current = _now(now)
    validate_state(state)
    result = copy.deepcopy(state)
    task = _leased_task(result, task_id, owner, run_id, current)
    can_retry = retryable is True and task["attempts"] < task["max_attempts"] and not result["global_hold"] and not result["emergency_stop"]
    task["status"] = "queued" if can_retry else "failed"
    task["updated_at"] = _iso(current)
    result["active_lease"] = None
    result["revision"] += 1
    validate_state(result)
    return result


def expire_lease(state: dict, *, now: datetime | None = None) -> dict:
    current = _now(now)
    validate_state(state)
    result = copy.deepcopy(state)
    lease = result["active_lease"]
    if lease is None:
        raise QueueTransitionError("no_active_lease")
    if _parse_time(lease["expires_at"], "lease_expiry") > current:
        raise QueueTransitionError("lease_not_expired")
    task = next(item for item in result["tasks"] if item["task_id"] == lease["task_id"])
    retry_allowed = task["attempts"] < task["max_attempts"] and not result["global_hold"] and not result["emergency_stop"]
    task["status"] = "queued" if retry_allowed else "failed"
    task["updated_at"] = _iso(current)
    result["active_lease"] = None
    result["revision"] += 1
    validate_state(result)
    return result


def complete_review_pending(
    state: dict,
    *,
    task_id: str,
    attestation: dict,
    completion_attestation_verifier: Callable[[dict, dict], bool],
    now: datetime | None = None,
) -> dict:
    """Atomically mark a review-pending task done and consume its completion nonce.

    The verifier must validate the signed Supervisor envelope, trusted issuer,
    REA PASS, Recovery AI CLEAR, current human review, and consumed task approval.
    The returned state (including the replay marker) must be committed by the
    caller in one durable CAS transaction; this pure function performs no I/O.
    """
    current = _now(now)
    validate_state(state)
    if state["global_hold"]:
        raise QueueTransitionError("global_hold_active")
    if state["emergency_stop"]:
        raise QueueTransitionError("emergency_stop_active")
    if not callable(completion_attestation_verifier):
        raise QueueTransitionError("completion_attestation_verifier_required")
    task = next((item for item in state["tasks"] if item.get("task_id") == task_id), None)
    if task is None:
        raise QueueTransitionError("task_not_found")
    evidence = task.get("review_evidence")
    if isinstance(evidence, dict):
        prior_nonce = evidence.get("run_nonce")
        if prior_nonce in state.get("consumed_completion_nonces", []):
            raise QueueTransitionError("completion_nonce_replay_rejected")
    if task.get("status") != "review_pending":
        raise QueueTransitionError("task_not_review_pending")
    if not isinstance(evidence, dict):
        raise QueueTransitionError("review_pending_evidence_missing")
    if not isinstance(attestation, dict):
        raise QueueTransitionError("completion_attestation_invalid")

    required = {
        "task_id": task_id,
        "logical_task_id": task.get("logical_task_id", task_id),
        "source_sha": task.get("base_sha"),
        "produced_sha": evidence.get("produced_sha"),
        "run_nonce": evidence.get("run_nonce"),
        "lease_id": evidence.get("lease_id"),
        "lease_owner": evidence.get("lease_owner"),
        "lease_run_id": evidence.get("lease_run_id"),
        "source_run_id": evidence.get("source_run_id"),
        "source_run_attempt": evidence.get("source_run_attempt"),
        "verification_run_id": evidence.get("verification_run_id"),
        "verification_run_attempt": evidence.get("verification_run_attempt"),
        "candidate_evidence_sha256": evidence.get("candidate_evidence_sha256"),
        "receipt_sha256": evidence.get("receipt_sha256"),
    }
    if any(value is None for value in required.values()):
        raise QueueTransitionError("completion_binding_incomplete")
    expected_attestation_keys = set(required) | {"envelope_sha256"}
    if set(attestation) != expected_attestation_keys:
        raise QueueTransitionError("completion_attestation_shape_mismatch")
    if any(attestation.get(key) != value for key, value in required.items()):
        raise QueueTransitionError("completion_attestation_binding_mismatch")
    envelope_digest = attestation.get("envelope_sha256")
    if (not isinstance(envelope_digest, str) or len(envelope_digest) != 64
            or any(char not in "0123456789abcdef" for char in envelope_digest)):
        raise QueueTransitionError("completion_attestation_digest_invalid")
    if evidence.get("status") != "VERIFIED_PENDING_REVIEW" or evidence.get("completion_authorized") is not False:
        raise QueueTransitionError("review_pending_state_invalid")
    if evidence.get("human_review_required") is not True:
        raise QueueTransitionError("human_review_requirement_missing")
    if any(evidence.get(key) is not False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "recovery_ai_resume_authorized", "merge_deploy_authorized",
    )):
        raise QueueTransitionError("review_pending_authority_flags_invalid")
    if _parse_time(evidence.get("lease_expires_at"), "lease_expiry") <= current:
        raise QueueTransitionError("review_pending_lease_expired")

    nonce = evidence["run_nonce"]
    consumed = state.get("consumed_completion_nonces", [])
    if nonce in consumed:
        raise QueueTransitionError("completion_nonce_replay_rejected")
    try:
        verified = completion_attestation_verifier(copy.deepcopy(attestation), copy.deepcopy(required))
    except Exception:
        raise QueueTransitionError("completion_attestation_verification_failed") from None
    if verified is not True:
        raise QueueTransitionError("completion_attestation_verification_failed")

    result = copy.deepcopy(state)
    result_task = next(item for item in result["tasks"] if item["task_id"] == task_id)
    result_task["status"] = "done"
    result_task["completed_at"] = _iso(current)
    result_task["completion_attestation_sha256"] = attestation.get("envelope_sha256")
    result_task["updated_at"] = _iso(current)
    result.setdefault("consumed_completion_nonces", []).append(nonce)
    result["revision"] += 1
    validate_state(result)
    return result
