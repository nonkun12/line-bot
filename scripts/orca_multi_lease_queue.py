"""Independent multi-lease queue state machine.

Pure transitions only: persistence must atomically compare-and-swap revision.
This queue does not authorize patch application, merge, deployment, or execution.
"""
from __future__ import annotations

import copy
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable


class MultiLeaseError(ValueError):
    """Fail-closed queue transition rejection."""


def _time(value):
    current = value or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise MultiLeaseError("timezone_aware_time_required")
    return current.astimezone(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse(value):
    if not isinstance(value, str):
        raise MultiLeaseError("lease_expiry_invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MultiLeaseError("lease_expiry_invalid") from None
    if result.tzinfo is None:
        raise MultiLeaseError("lease_expiry_timezone_missing")
    return result.astimezone(timezone.utc)


def new_state(*, tasks=None, global_hold=False, emergency_stop=False):
    return {
        "schema_version": 1, "revision": 0,
        "global_hold": global_hold, "emergency_stop": emergency_stop,
        "tasks": copy.deepcopy(tasks or []), "leases": {}, "results": [],
    }


def validate_state(state):
    if not isinstance(state, dict) or state.get("schema_version") != 1:
        raise MultiLeaseError("state_schema_invalid")
    if type(state.get("revision")) is not int or state["revision"] < 0:
        raise MultiLeaseError("revision_invalid")
    if type(state.get("global_hold")) is not bool or type(state.get("emergency_stop")) is not bool:
        raise MultiLeaseError("safety_flags_invalid")
    if not isinstance(state.get("tasks"), list) or not isinstance(state.get("leases"), dict):
        raise MultiLeaseError("queue_collections_invalid")
    if not isinstance(state.get("results"), list):
        raise MultiLeaseError("append_only_results_invalid")
    task_ids, active = set(), set()
    for task in state["tasks"]:
        if not isinstance(task, dict):
            raise MultiLeaseError("task_invalid")
        tid = task.get("task_id")
        if not isinstance(tid, str) or not tid.strip() or tid in task_ids:
            raise MultiLeaseError("task_identity_invalid")
        task_ids.add(tid)
        if task.get("status") not in {"queued", "leased", "quarantined", "review_pending", "done", "failed"}:
            raise MultiLeaseError("task_status_invalid")
        sha = task.get("base_sha")
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise MultiLeaseError("task_base_sha_invalid")
        if type(task.get("attempts")) is not int or task["attempts"] < 0:
            raise MultiLeaseError("task_attempts_invalid")
        if type(task.get("max_attempts")) is not int or not 1 <= task["max_attempts"] <= 3:
            raise MultiLeaseError("task_max_attempts_invalid")
        lease_id = task.get("active_lease_id")
        if task["status"] in {"leased", "quarantined"}:
            if not isinstance(lease_id, str) or lease_id not in state["leases"] or lease_id in active:
                raise MultiLeaseError("task_lease_binding_invalid")
            active.add(lease_id)
        elif lease_id is not None:
            raise MultiLeaseError("inactive_task_has_lease")
        if task["status"] == "quarantined":
            reason = task.get("quarantine_reason")
            if not isinstance(reason, str) or not reason.strip() or len(reason) > 120:
                raise MultiLeaseError("quarantine_reason_invalid")
        elif "quarantine_reason" in task:
            raise MultiLeaseError("unexpected_quarantine_reason")
    if active != set(state["leases"]):
        raise MultiLeaseError("orphan_or_duplicate_lease")
    for lease_id, lease in state["leases"].items():
        if not isinstance(lease_id, str) or len(lease_id) != 64 or not isinstance(lease, dict):
            raise MultiLeaseError("lease_invalid")
        if lease.get("lease_id") != lease_id:
            raise MultiLeaseError("lease_identity_invalid")
        if lease.get("task_id") not in task_ids or not all(
            isinstance(lease.get(k), str) and lease[k] for k in ("owner", "run_id", "expires_at", "base_sha")
        ):
            raise MultiLeaseError("lease_binding_invalid")
        nonce = lease.get("run_nonce")
        attempt = lease.get("execution_attempt")
        task = next(row for row in state["tasks"] if row["task_id"] == lease["task_id"])
        if not isinstance(nonce, str) or len(nonce) != 32 or any(c not in "0123456789abcdef" for c in nonce):
            raise MultiLeaseError("lease_run_nonce_invalid")
        if type(attempt) is not int or attempt <= 0 or attempt != lease.get("attempt") or attempt != task["attempts"]:
            raise MultiLeaseError("lease_execution_attempt_invalid")
        if type(lease.get("run_attempt")) is not int or lease["run_attempt"] <= 0:
            raise MultiLeaseError("lease_run_attempt_invalid")
        _parse(lease["expires_at"])
    # Results are immutable records; no task can have two terminal records for one lease.
    seen = set()
    for result in state["results"]:
        if not isinstance(result, dict) or not isinstance(result.get("lease_id"), str):
            raise MultiLeaseError("result_invalid")
        key = result["lease_id"]
        if key in seen:
            raise MultiLeaseError("duplicate_result_for_lease")
        seen.add(key)
        if result.get("status") not in {"completed", "failed", "expired"}:
            raise MultiLeaseError("result_status_invalid")
        if not isinstance(result.get("evidence_sha256"), str) or len(result["evidence_sha256"]) != 64:
            raise MultiLeaseError("result_evidence_digest_invalid")
    return state


def _cas(state, expected_revision):
    validate_state(state)
    if type(expected_revision) is not int or state["revision"] != expected_revision:
        raise MultiLeaseError("revision_conflict")
    if state["global_hold"]:
        raise MultiLeaseError("global_hold_active")
    if state["emergency_stop"]:
        raise MultiLeaseError("emergency_stop_active")
    return copy.deepcopy(state)


def claim_batch(state, *, expected_revision, workers, approval_verifier,
                task_validator, max_claims=3, lease_seconds=900, now=None):
    """Atomically claim up to three distinct tasks for distinct worker/run pairs."""
    current = _time(now)
    result = _cas(state, expected_revision)
    if type(max_claims) is not int or not 1 <= max_claims <= 3:
        raise MultiLeaseError("claim_limit_invalid")
    if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
        raise MultiLeaseError("lease_duration_invalid")
    if not isinstance(workers, list) or not workers or len(workers) > max_claims:
        raise MultiLeaseError("workers_invalid")
    if not callable(approval_verifier) or not callable(task_validator):
        raise MultiLeaseError("claim_verifiers_required")
    identities = [(w.get("owner"), w.get("run_id")) for w in workers if isinstance(w, dict)]
    if len(identities) != len(workers) or any(not isinstance(a, str) or not a.strip() for pair in identities for a in pair):
        raise MultiLeaseError("worker_identity_invalid")
    if len(set(identities)) != len(identities) or len({a for a, _ in identities}) != len(identities):
        raise MultiLeaseError("worker_identity_reused")
    # Low-level queue callers may omit the workflow attempt; the production
    # runtime separately requires an explicit GitHub-derived value.
    if any(type(w.get("run_attempt", 1)) is not int or w.get("run_attempt", 1) <= 0 for w in workers):
        raise MultiLeaseError("worker_run_attempt_invalid")
    if result["leases"]:
        # Existing leases may coexist; only tasks without an active lease are eligible.
        pass
    available = [t for t in result["tasks"] if t["status"] == "queued"]
    count = min(len(workers), len(available))
    if count == 0:
        raise MultiLeaseError("queue_empty")
    selected = available[:count]
    # All preflight and approval checks happen before any mutation.
    for task in selected:
        try:
            if task_validator(copy.deepcopy(task)) is not True:
                raise MultiLeaseError("task_preflight_rejected")
            approval = task.get("approval")
            if not isinstance(approval, dict) or approval.get("task_id") != task["task_id"] or approval.get("base_sha") != task["base_sha"]:
                raise MultiLeaseError("approval_scope_mismatch")
            if approval_verifier(copy.deepcopy(approval), copy.deepcopy(task)) is not True:
                raise MultiLeaseError("approval_verification_failed")
        except MultiLeaseError:
            raise
        except Exception:
            raise MultiLeaseError("claim_preflight_exception") from None
        if task["attempts"] >= task["max_attempts"]:
            raise MultiLeaseError("retry_exhausted")
    claims = []
    expiry = _iso(current + timedelta(seconds=lease_seconds))
    for task, worker in zip(selected, workers):
        task["attempts"] += 1
        task["status"] = "leased"
        lease_id = hashlib.sha256("\0".join((
            str(expected_revision), task["task_id"], worker["owner"], worker["run_id"],
            str(task["attempts"]), task["base_sha"], expiry,
        )).encode()).hexdigest()
        lease = {
            "lease_id": lease_id, "task_id": task["task_id"],
            "owner": worker["owner"], "run_id": worker["run_id"],
            "run_attempt": worker.get("run_attempt", 1),
            "base_sha": task["base_sha"], "expires_at": expiry,
            "attempt": task["attempts"],
            "execution_attempt": task["attempts"],
            "run_nonce": secrets.token_hex(16),
        }
        task["active_lease_id"] = lease_id
        result["leases"][lease_id] = lease
        claims.append(copy.deepcopy(lease))
    result["revision"] += 1
    validate_state(result)
    return result, claims


def _bound_lease(state, lease_id, *, owner, run_id, base_sha, current, allow_expired=False):
    lease = state["leases"].get(lease_id)
    if not isinstance(lease, dict):
        raise MultiLeaseError("lease_not_found")
    if lease.get("owner") != owner or lease.get("run_id") != run_id:
        raise MultiLeaseError("lease_owner_or_run_mismatch")
    if lease.get("base_sha") != base_sha:
        raise MultiLeaseError("lease_base_sha_mismatch")
    if not allow_expired and _parse(lease["expires_at"]) <= current:
        raise MultiLeaseError("lease_expired")
    task = next(t for t in state["tasks"] if t["task_id"] == lease["task_id"])
    if task.get("active_lease_id") != lease_id or task.get("base_sha") != base_sha:
        raise MultiLeaseError("task_lease_or_base_mismatch")
    if task.get("status") != "leased":
        raise MultiLeaseError("task_not_in_leased_state")
    return lease, task


def quarantine_lease(state, *, expected_revision, lease_id, owner, run_id,
                     base_sha, reason, now=None):
    """Freeze an uncertain execution while retaining its lease; no expiry/reclaim."""
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 120:
        raise MultiLeaseError("quarantine_reason_invalid")
    lease, task = _bound_lease(
        result, lease_id, owner=owner, run_id=run_id,
        base_sha=base_sha, current=current, allow_expired=True,
    )
    task["status"] = "quarantined"
    task["quarantine_reason"] = reason
    task["updated_at"] = _iso(current)
    result["revision"] += 1
    validate_state(result)
    return result


def _finish(state, *, expected_revision, lease_id, owner, run_id, base_sha,
            status, evidence_sha256, retryable=False, now=None):
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(evidence_sha256, str) or len(evidence_sha256) != 64 or any(c not in "0123456789abcdef" for c in evidence_sha256):
        raise MultiLeaseError("evidence_digest_invalid")
    lease, task = _bound_lease(result, lease_id, owner=owner, run_id=run_id, base_sha=base_sha, current=current)
    del result["leases"][lease_id]
    task["active_lease_id"] = None
    if status == "completed":
        task["status"] = "review_pending"
    elif status == "failed":
        task["status"] = "queued" if retryable is True and task["attempts"] < task["max_attempts"] else "failed"
    task["updated_at"] = _iso(current)
    result["results"].append({
        "lease_id": lease_id, "task_id": task["task_id"], "owner": owner,
        "run_id": run_id, "base_sha": base_sha, "status": status,
        "evidence_sha256": evidence_sha256, "recorded_at": _iso(current),
    })
    result["revision"] += 1
    validate_state(result)
    return result


def complete_lease(state, *, expected_revision, lease_id, owner, run_id,
                   base_sha, evidence_sha256, now=None):
    """Finish execution into review_pending; never marks the task done or authorizes merge."""
    return _finish(state, expected_revision=expected_revision, lease_id=lease_id,
                   owner=owner, run_id=run_id, base_sha=base_sha,
                   status="completed", evidence_sha256=evidence_sha256, now=now)


def fail_lease(state, *, expected_revision, lease_id, owner, run_id,
               base_sha, evidence_sha256, retryable=False, now=None):
    return _finish(state, expected_revision=expected_revision, lease_id=lease_id,
                   owner=owner, run_id=run_id, base_sha=base_sha,
                   status="failed", evidence_sha256=evidence_sha256,
                   retryable=retryable, now=now)


def expire_leases(state, *, expected_revision, now=None):
    """Quarantine newly expired leases; retain bindings and never mint receipts."""
    current = _time(now)
    result = _cas(state, expected_revision)
    expired = [lease for lease in result["leases"].values() if _parse(lease["expires_at"]) <= current]
    if not expired:
        raise MultiLeaseError("no_expired_leases")
    # A previously quarantined lease must not block unrelated expired leases
    # from being quarantined in the same atomic transition.
    newly_quarantined = []
    for lease in expired:
        task = next(t for t in result["tasks"] if t["task_id"] == lease["task_id"])
        if task.get("status") == "quarantined":
            continue
        if task.get("status") != "leased":
            raise MultiLeaseError("expired_lease_task_state_invalid")
        newly_quarantined.append((lease, task))
    if not newly_quarantined:
        raise MultiLeaseError("quarantined_lease_requires_manual_recovery")
    # An expired lease is ambiguous: the worker may have completed execution
    # while its result/attestation was delayed. Never auto-release or re-claim.
    for lease, task in newly_quarantined:
        task["status"] = "quarantined"
        task["quarantine_reason"] = "lease_expired_unresolved"
        task["updated_at"] = _iso(current)
    result["revision"] += 1
    validate_state(result)
    return result
