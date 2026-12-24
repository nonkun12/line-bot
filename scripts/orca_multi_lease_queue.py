"""Independent multi-lease queue state machine.

Pure transitions only: persistence must atomically compare-and-swap revision.
This queue does not authorize patch application, merge, deployment, or execution.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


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
        # Append-only ledgers. A Recovery AI retry consumes each approval and
        # authorization exactly once; prior failures are never edited in place.
        "consumed_approval_ids": [], "consumed_retry_authorizations": [],
        "lease_releases": [],
    }


def logical_task_id(task: dict[str, Any]) -> str:
    """Return the catalog-bound task id for a task or a retry attempt record."""
    if not isinstance(task, dict):
        raise MultiLeaseError("task_invalid")
    value = task.get("logical_task_id")
    if not isinstance(value, str) or not value.strip():
        value = task.get("task_id")
    if not isinstance(value, str) or not value.strip():
        raise MultiLeaseError("task_identity_invalid")
    return value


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
    for ledger in ("consumed_approval_ids", "consumed_retry_authorizations"):
        values = state.get(ledger, [])
        if (
            not isinstance(values, list)
            or len(values) != len(set(values))
            or any(not isinstance(value, str) or not value.strip() for value in values)
        ):
            raise MultiLeaseError("consumption_ledger_invalid")
    task_ids, active = set(), set()
    for task in state["tasks"]:
        if not isinstance(task, dict):
            raise MultiLeaseError("task_invalid")
        tid = task.get("task_id")
        if not isinstance(tid, str) or not tid.strip() or tid in task_ids:
            raise MultiLeaseError("task_identity_invalid")
        task_ids.add(tid)
        if task.get("status") not in {"queued", "leased", "review_pending", "done", "failed"}:
            raise MultiLeaseError("task_status_invalid")
        sha = task.get("base_sha")
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise MultiLeaseError("task_base_sha_invalid")
        if type(task.get("attempts")) is not int or task["attempts"] < 0:
            raise MultiLeaseError("task_attempts_invalid")
        if type(task.get("max_attempts")) is not int or not 1 <= task["max_attempts"] <= 3:
            raise MultiLeaseError("task_max_attempts_invalid")
        lease_id = task.get("active_lease_id")
        if task["status"] == "leased":
            if not isinstance(lease_id, str) or lease_id not in state["leases"] or lease_id in active:
                raise MultiLeaseError("task_lease_binding_invalid")
            active.add(lease_id)
        elif lease_id is not None:
            raise MultiLeaseError("inactive_task_has_lease")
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
        _parse(lease["expires_at"])
    releases = state.get("lease_releases", [])
    if not isinstance(releases, list):
        raise MultiLeaseError("lease_release_ledger_invalid")
    released_ids = set()
    for release in releases:
        if (
            not isinstance(release, dict)
            or not isinstance(release.get("lease_id"), str)
            or len(release["lease_id"]) != 64
            or release["lease_id"] in released_ids
            or not isinstance(release.get("task_id"), str)
            or not isinstance(release.get("reason"), str)
            or not release["reason"]
            or not isinstance(release.get("released_at"), str)
        ):
            raise MultiLeaseError("lease_release_record_invalid")
        released_ids.add(release["lease_id"])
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
    candidate = copy.deepcopy(state)
    # Legacy states predate the ledgers; they start empty on first transition.
    candidate.setdefault("consumed_approval_ids", [])
    candidate.setdefault("consumed_retry_authorizations", [])
    candidate.setdefault("lease_releases", [])
    return candidate


def claim_batch(state, *, expected_revision, workers, approval_verifier,
                task_validator, max_claims=3, lease_seconds=900, now=None,
                require_three_worker_ids=False):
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
    if type(require_three_worker_ids) is not bool:
        raise MultiLeaseError("worker_run_id_policy_invalid")
    identities = [(w.get("owner"), w.get("run_id")) for w in workers if isinstance(w, dict)]
    if len(identities) != len(workers) or any(not isinstance(a, str) or not a.strip() for pair in identities for a in pair):
        raise MultiLeaseError("worker_identity_invalid")
    if len(set(identities)) != len(identities):
        raise MultiLeaseError("worker_identity_reused")
    if require_three_worker_ids:
        if max_claims != 3 or len(workers) != 3:
            raise MultiLeaseError("three_worker_identity_set_required")
        # Each worker must be a real, independently addressable GitHub
        # Actions run. Parent-run suffixes (for example "123:1") are synthetic
        # identities and are never admissible execution principals.
        run_ids = [pair[1] for pair in identities]
        if (any(not re.fullmatch(r"[1-9][0-9]{0,19}", run_id) for run_id in run_ids)
                or len(set(run_ids)) != 3):
            raise MultiLeaseError("three_worker_run_id_set_invalid")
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
            "base_sha": task["base_sha"], "expires_at": expiry,
            "attempt": task["attempts"],
        }
        task["active_lease_id"] = lease_id
        result["leases"][lease_id] = lease
        claims.append(copy.deepcopy(lease))
    result["revision"] += 1
    validate_state(result)
    return result, claims


def _prior_evidence_digest(state, source_task_id):
    """Fingerprint immutable prior receipts without copying or editing them."""
    digests = sorted(
        row["evidence_sha256"] for row in state["results"]
        if row.get("task_id") == source_task_id
    )
    return hashlib.sha256(json.dumps(
        digests, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def readmit_failed_tasks(state, *, expected_revision, readmissions,
                         approval_verifier, recovery_authorizer, now=None):
    """Atomically append three new retry attempts for three failed tasks.

    Failed tasks, their leases, results and REA evidence are never modified.
    Each retry has a unique ``task_id``/``attempt_id`` while ``logical_task_id``
    stays bound to the catalog entry used by worker validation. Every preflight
    runs before any mutation, so a partial three-task registration is impossible.
    """
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(readmissions, list) or len(readmissions) != 3:
        raise MultiLeaseError("exactly_three_readmissions_required")
    if not callable(approval_verifier) or not callable(recovery_authorizer):
        raise MultiLeaseError("readmission_verifiers_required")
    tasks_by_id = {task["task_id"]: task for task in result["tasks"]}
    existing_ids = set(tasks_by_id)
    existing_approvals = {
        row["approval"].get("approval_id") for row in result["tasks"]
        if isinstance(row.get("approval"), dict)
    }
    approval_ids = set(result["consumed_approval_ids"]) | existing_approvals
    authorization_ids = set(result["consumed_retry_authorizations"])
    prepared = []
    for item in readmissions:
        if not isinstance(item, dict):
            raise MultiLeaseError("readmission_invalid")
        source_id = item.get("source_task_id")
        retry_id = item.get("retry_task_id")
        attempt_id = item.get("attempt_id")
        logical_id = item.get("logical_task_id")
        approval = item.get("approval")
        authorization = item.get("authorization")
        for value in (source_id, retry_id, attempt_id, logical_id):
            if not isinstance(value, str) or not value.strip():
                raise MultiLeaseError("readmission_identity_invalid")
        if retry_id in existing_ids or attempt_id in existing_ids:
            raise MultiLeaseError("retry_identity_collision")
        if retry_id != attempt_id:
            raise MultiLeaseError("retry_attempt_identity_mismatch")
        if any(row[0]["task_id"] in (retry_id, attempt_id) for row in prepared):
            raise MultiLeaseError("retry_identity_reused")
        source = tasks_by_id.get(source_id)
        if not isinstance(source, dict) or source.get("status") != "failed":
            raise MultiLeaseError("readmission_source_not_failed")
        if source.get("active_lease_id") is not None:
            raise MultiLeaseError("readmission_source_lease_active")
        if logical_task_id(source) != logical_id:
            raise MultiLeaseError("retry_logical_task_mismatch")
        retry_base_sha = item.get("base_sha", source.get("base_sha"))
        if (not isinstance(retry_base_sha, str) or len(retry_base_sha) != 40
                or any(char not in "0123456789abcdef" for char in retry_base_sha)):
            raise MultiLeaseError("retry_base_sha_invalid")
        if (
            not isinstance(approval, dict)
            or approval.get("task_id") != retry_id
            or approval.get("base_sha") != retry_base_sha
        ):
            raise MultiLeaseError("readmission_approval_scope_mismatch")
        approval_id = approval.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id.strip() or approval_id in approval_ids:
            raise MultiLeaseError("approval_reused")
        if _parse(approval.get("expires_at")) <= current:
            raise MultiLeaseError("approval_expired")
        if not isinstance(authorization, dict) or authorization.get("action") != "RETRY_AUTHORIZED":
            raise MultiLeaseError("retry_not_authorized")
        authorization_id = authorization.get("authorization_id")
        if (
            not isinstance(authorization_id, str) or not authorization_id.strip()
            or authorization_id in authorization_ids
        ):
            raise MultiLeaseError("retry_authorization_reused")
        if authorization.get("task_id") != logical_id:
            raise MultiLeaseError("retry_authorization_scope_mismatch")
        retry_task = {
            "task_id": retry_id,
            "attempt_id": attempt_id,
            "logical_task_id": logical_id,
            "source_task_id": source_id,
            "base_sha": retry_base_sha,
            "status": "queued",
            "attempts": 0,
            "max_attempts": 1,
            "active_lease_id": None,
            "approval": copy.deepcopy(approval),
            "retry_of": source_id,
            "source_attempt_id": source.get("attempt_id", source_id),
            "retry_authorization_id": authorization_id,
            "source_evidence_sha256": item.get("source_evidence_sha256"),
            "source_worker_run_id": item.get("source_worker_run_id"),
            "retry_decision": {
                "action": "RETRY_AUTHORIZED",
                "reason": authorization.get("reason", ""),
                "fingerprint": authorization.get("fingerprint", ""),
                "consecutive_failures": authorization.get("consecutive_failures", 0),
            },
            "prior_evidence_sha256": _prior_evidence_digest(result, source_id),
            "created_at": _iso(current),
        }
        # Scope fields must be exactly the ones the approval was signed over;
        # catalog-approved values travel with the readmission, with a legacy
        # source fallback only for callers that predate that binding.
        for key in ("allowed_paths", "instruction_sha256"):
            value = item.get(key, source.get(key))
            if key in item or key in source:
                retry_task[key] = copy.deepcopy(value)
        if logical_id != source_id:
            retry_task["retry_source_task_id"] = source_id
        try:
            if recovery_authorizer(
                copy.deepcopy(item), copy.deepcopy(source), copy.deepcopy(authorization),
            ) is not True:
                raise MultiLeaseError("recovery_authorization_rejected")
            if approval_verifier(copy.deepcopy(approval), copy.deepcopy(retry_task)) is not True:
                raise MultiLeaseError("readmission_approval_verification_failed")
        except MultiLeaseError:
            raise
        except Exception:
            raise MultiLeaseError("readmission_preflight_exception") from None
        prepared.append((retry_task, approval_id, authorization_id))

    for retry_task, approval_id, authorization_id in prepared:
        result["tasks"].append(retry_task)
        result["consumed_approval_ids"].append(approval_id)
        result["consumed_retry_authorizations"].append(authorization_id)
    result["revision"] += 1
    validate_state(result)
    return result


def _bound_lease(state, lease_id, *, owner, run_id, base_sha, current):
    lease = state["leases"].get(lease_id)
    if not isinstance(lease, dict):
        raise MultiLeaseError("lease_not_found")
    if lease.get("owner") != owner or lease.get("run_id") != run_id:
        raise MultiLeaseError("lease_owner_or_run_mismatch")
    if lease.get("base_sha") != base_sha:
        raise MultiLeaseError("lease_base_sha_mismatch")
    if _parse(lease["expires_at"]) <= current:
        raise MultiLeaseError("lease_expired")
    task = next(t for t in state["tasks"] if t["task_id"] == lease["task_id"])
    if task.get("active_lease_id") != lease_id or task.get("base_sha") != base_sha:
        raise MultiLeaseError("task_lease_or_base_mismatch")
    return lease, task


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


def release_claimed_lease(
    state, *, expected_revision, lease_id, owner, run_id, base_sha,
    reason, now=None,
):
    """Roll back a claim rejected by a fresh safety gate before worker start.

    The lease is removed, the queue task is returned to queued, and the attempt
    counter is restored because no worker was constructed or executed.
    """
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(reason, str) or not reason.strip():
        raise MultiLeaseError("lease_release_reason_invalid")
    lease, task = _bound_lease(
        result, lease_id, owner=owner, run_id=run_id,
        base_sha=base_sha, current=current,
    )
    if task["attempts"] < 1:
        raise MultiLeaseError("lease_attempt_counter_invalid")
    del result["leases"][lease_id]
    task["active_lease_id"] = None
    task["attempts"] -= 1
    task["status"] = "queued"
    task["updated_at"] = _iso(current)
    result["lease_releases"].append({
        "lease_id": lease_id,
        "task_id": task["task_id"],
        "owner": owner,
        "run_id": run_id,
        "base_sha": base_sha,
        "reason": reason,
        "released_at": _iso(current),
    })
    result["revision"] += 1
    validate_state(result)
    return result


def expire_leases(state, *, expected_revision, now=None):
    """Expire all stale leases in one CAS transition and append immutable receipts."""
    current = _time(now)
    result = _cas(state, expected_revision)
    expired = [lease for lease in result["leases"].values() if _parse(lease["expires_at"]) <= current]
    if not expired:
        raise MultiLeaseError("no_expired_leases")
    for lease in expired:
        lease_id = lease["lease_id"]
        task = next(t for t in result["tasks"] if t["task_id"] == lease["task_id"])
        del result["leases"][lease_id]
        task["active_lease_id"] = None
        # An expired lease has no verified worker receipt. Never silently
        # requeue it under the original approval: Recovery AI must inspect the
        # expiry evidence and issue a separately signed retry admission.
        task["status"] = "failed"
        task["updated_at"] = _iso(current)
        digest = hashlib.sha256(("expired:" + lease_id).encode()).hexdigest()
        result["results"].append({
            "lease_id": lease_id, "task_id": task["task_id"],
            "owner": lease["owner"], "run_id": lease["run_id"],
            "base_sha": lease["base_sha"], "status": "expired",
            "evidence_sha256": digest, "recorded_at": _iso(current),
        })
    result["revision"] += 1
    validate_state(result)
    return result
