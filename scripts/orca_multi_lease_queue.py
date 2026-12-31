"""Independent multi-lease queue state machine.

Pure transitions only: persistence must atomically compare-and-swap revision.
This queue does not authorize patch application, merge, deployment, or execution.
"""
from __future__ import annotations

import copy
import hashlib
import re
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
        "consumed_retry_approvals": [],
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
    consumed = state.get("consumed_retry_approvals", [])
    if not isinstance(consumed, list):
        raise MultiLeaseError("retry_approval_consumption_invalid")
    consumed_ids, consumed_nonces = set(), set()
    for row in consumed:
        if not isinstance(row, dict):
            raise MultiLeaseError("retry_approval_consumption_invalid")
        approval_id, nonce = row.get("approval_id"), row.get("nonce")
        if (not isinstance(approval_id, str) or not approval_id
                or not isinstance(nonce, str) or not nonce
                or approval_id in consumed_ids or nonce in consumed_nonces):
            raise MultiLeaseError("retry_approval_replay_record_invalid")
        consumed_ids.add(approval_id)
        consumed_nonces.add(nonce)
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
    # Results are immutable records; no task can have two terminal records for one lease.
    seen = set()
    for result in state["results"]:
        if not isinstance(result, dict) or not isinstance(result.get("lease_id"), str):
            raise MultiLeaseError("result_invalid")
        key = result["lease_id"]
        if key in seen:
            raise MultiLeaseError("duplicate_result_for_lease")
        seen.add(key)
        if result.get("status") not in {"completed", "failed", "expired", "not_started"}:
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
                task_validator, max_claims=3, lease_seconds=900, now=None, task_ids=None):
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
    if result["leases"]:
        # Existing leases may coexist; only tasks without an active lease are eligible.
        pass
    available = [t for t in result["tasks"] if t["status"] == "queued"]
    if task_ids is None:
        count = min(len(workers), len(available))
        if count == 0:
            raise MultiLeaseError("queue_empty")
        selected = available[:count]
    else:
        if (not isinstance(task_ids, list) or len(task_ids) != len(workers)
                or any(not isinstance(task_id, str) or not task_id.strip() for task_id in task_ids)
                or len(set(task_ids)) != len(task_ids)):
            raise MultiLeaseError("claim_task_id_set_invalid")
        available_by_id = {task["task_id"]: task for task in available}
        if any(task_id not in available_by_id for task_id in task_ids):
            raise MultiLeaseError("claim_requested_task_not_queued")
        selected = [available_by_id[task_id] for task_id in task_ids]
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
        # Carry Recovery AI child lineage into the lease so terminal receipts
        # remain independently traceable after the task leaves the queue.
        for key in (
            "recovery_parent_task_id", "recovery_source_lease_id",
            "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
            "recovery_evidence_sha256", "recovery_queue_revision", "recovery_queue_ref_sha",
            "recovery_human_approved_readmission",
        ):
            if key in task:
                lease[key] = task[key]
        has_source_id = "source_run_id" in worker
        has_source_attempt = "source_run_attempt" in worker
        has_source_workflow = "source_workflow" in worker
        has_source_repository = "source_repository" in worker
        if has_source_id != has_source_attempt or has_source_workflow != has_source_repository:
            raise MultiLeaseError("worker_source_provenance_incomplete")
        if has_source_workflow and not has_source_id:
            raise MultiLeaseError("worker_source_provenance_incomplete")
        if has_source_id:
            source_run_id = worker["source_run_id"]
            source_attempt = worker["source_run_attempt"]
            if (not isinstance(source_run_id, str) or not source_run_id.isdigit()
                    or int(source_run_id) <= 0
                    or type(source_attempt) is not int or source_attempt <= 0):
                raise MultiLeaseError("worker_source_provenance_invalid")
            lease.update({
                "source_run_id": source_run_id,
                "source_run_attempt": source_attempt,
            })
        if has_source_workflow:
            if (not isinstance(worker["source_workflow"], str) or not worker["source_workflow"].strip()
                    or not isinstance(worker["source_repository"], str) or not worker["source_repository"].strip()):
                raise MultiLeaseError("worker_source_provenance_invalid")
            lease.update({
                "source_workflow": worker["source_workflow"],
                "source_repository": worker["source_repository"],
            })
        task["active_lease_id"] = lease_id
        result["leases"][lease_id] = lease
        claims.append(copy.deepcopy(lease))
    result["revision"] += 1
    validate_state(result)
    return result, claims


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
    receipt = {
        "lease_id": lease_id, "task_id": task["task_id"], "owner": owner,
        "run_id": run_id, "base_sha": base_sha, "status": status,
        "attempt": lease["attempt"],
        "evidence_sha256": evidence_sha256, "recorded_at": _iso(current),
    }
    if status == "failed":
        # Persist the Recovery AI's conservative decision in the same CAS
        # transaction as the terminal receipt. This is a HOLD event only:
        # it does not assert REA/Control Tower PASS or authorize retry/resume.
        receipt["recovery_ai_hold"] = {
            "decision": "HOLD",
            "reason_code": "worker_failure_receipt",
            "fingerprint": evidence_sha256,
            "requires_human": True,
            "retry_authorized": False,
            "resume_authorized": False,
            "hold_clear_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }
    # Preserve the exact source workflow attempt identity from the lease in
    # the immutable terminal receipt; retry admission must not infer it later.
    for key in ("source_run_id", "source_run_attempt", "source_workflow", "source_repository",
                "recovery_parent_task_id", "recovery_source_lease_id",
                "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
                "recovery_evidence_sha256", "recovery_queue_revision", "recovery_queue_ref_sha",
                "recovery_human_approved_readmission"):
        if key in lease:
            receipt[key] = lease[key]
    result["results"].append(receipt)
    result["revision"] += 1
    validate_state(result)
    return result



def release_unstarted_lease(state, *, expected_revision, lease_id, owner, run_id,
                            base_sha, evidence_sha256, now=None):
    """Release a claim only when its worker callback was never entered."""
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(evidence_sha256, str) or len(evidence_sha256) != 64 or any(
        c not in "0123456789abcdef" for c in evidence_sha256
    ):
        raise MultiLeaseError("evidence_digest_invalid")
    lease, task = _bound_lease(
        result, lease_id, owner=owner, run_id=run_id,
        base_sha=base_sha, current=current,
    )
    if task["attempts"] != lease.get("attempt"):
        raise MultiLeaseError("unstarted_attempt_binding_mismatch")
    del result["leases"][lease_id]
    task["active_lease_id"] = None
    task["attempts"] -= 1
    task["status"] = "queued"
    task["updated_at"] = _iso(current)
    receipt = {
        "lease_id": lease_id, "task_id": task["task_id"], "owner": owner,
        "run_id": run_id, "base_sha": base_sha, "status": "not_started",
        "attempt": lease["attempt"], "evidence_sha256": evidence_sha256,
        "recorded_at": _iso(current),
    }
    for key in ("source_run_id", "source_run_attempt", "source_workflow", "source_repository",
                "recovery_parent_task_id", "recovery_source_lease_id",
                "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
                "recovery_evidence_sha256", "recovery_queue_revision", "recovery_queue_ref_sha",
                "recovery_human_approved_readmission"):
        if key in lease:
            receipt[key] = lease[key]
    result["results"].append(receipt)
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
        task["status"] = "queued" if task["attempts"] < task["max_attempts"] else "failed"
        task["updated_at"] = _iso(current)
        digest = hashlib.sha256(("expired:" + lease_id).encode()).hexdigest()
        receipt = {
            "lease_id": lease_id, "task_id": task["task_id"],
            "owner": lease["owner"], "run_id": lease["run_id"],
            "base_sha": lease["base_sha"], "status": "expired",
            "attempt": lease["attempt"],
            "evidence_sha256": digest, "recorded_at": _iso(current),
            # Expiry is a worker failure signal too. Persist the conservative
            # Recovery AI HOLD in the same queue CAS as its immutable receipt.
            "recovery_ai_hold": {
                "decision": "HOLD",
                "reason_code": "worker_lease_expired",
                "fingerprint": digest,
                "requires_human": True,
                "retry_authorized": False,
                "resume_authorized": False,
                "hold_clear_authorized": False,
                "execution_authorized": False,
                "patch_authorized": False,
                "merge_deploy_authorized": False,
            },
        }
        for key in (
            "source_run_id", "source_run_attempt", "source_workflow", "source_repository",
            "recovery_parent_task_id", "recovery_source_lease_id",
            "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
            "recovery_evidence_sha256", "recovery_queue_revision", "recovery_queue_ref_sha",
            "recovery_human_approved_readmission",
        ):
            if key in lease:
                receipt[key] = lease[key]
        result["results"].append(receipt)
    result["revision"] += 1
    validate_state(result)
    return result


def expire_source_run_leases(
    state, *, expected_revision, source_run_id, source_run_attempt,
    source_workflow, source_repository, base_sha, task_ids, now=None,
):
    """CAS-expire exactly three leases from one completed source run.

    Unlike expire_leases(), this scoped transition never touches unrelated
    expired leases. It only terminalizes a fully expired, exhausted,
    provenance-matched three-worker batch.
    """
    current = _time(now)
    result = _cas(state, expected_revision)
    if (not isinstance(source_run_id, str) or not source_run_id.isdigit()
            or int(source_run_id) <= 0
            or type(source_run_attempt) is not int or source_run_attempt <= 0
            or source_workflow != ".github/workflows/distributed-autonomous-loop.yml"
            or not isinstance(source_repository, str) or source_repository.count("/") != 1
            or not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
            or not isinstance(task_ids, (list, tuple)) or len(task_ids) != 3
            or any(not isinstance(item, str) or not item.strip() for item in task_ids)
            or len(set(task_ids)) != 3):
        raise MultiLeaseError("source_run_expiry_identity_invalid")

    same_run_leases = [
        lease for lease in result["leases"].values()
        if isinstance(lease, dict) and lease.get("source_run_id") == source_run_id
    ]
    if any(
        lease.get("source_run_attempt") != source_run_attempt
        or lease.get("source_workflow") != source_workflow
        or lease.get("source_repository") != source_repository
        or lease.get("base_sha") != base_sha
        for lease in same_run_leases
    ):
        raise MultiLeaseError("source_run_expiry_provenance_ambiguous")
    if (len(same_run_leases) != 3
            or {lease.get("task_id") for lease in same_run_leases} != set(task_ids)):
        raise MultiLeaseError("source_run_expiry_requires_exact_three_leases")

    tasks_by_id = {task["task_id"]: task for task in result["tasks"]}
    for lease in same_run_leases:
        lease_id = lease.get("lease_id")
        task_id = lease.get("task_id")
        task = tasks_by_id.get(task_id)
        if (not isinstance(lease_id, str) or not isinstance(task, dict)
                or task.get("status") != "leased"
                or task.get("active_lease_id") != lease_id
                or task.get("attempts") != lease.get("attempt")
                or task.get("attempts") < task.get("max_attempts")
                or _parse(lease.get("expires_at")) > current
                or any(row.get("lease_id") == lease_id for row in result["results"])):
            raise MultiLeaseError("source_run_expiry_lease_not_terminal")
    for lease in same_run_leases:
        lease_id = lease["lease_id"]
        task = tasks_by_id[lease["task_id"]]
        del result["leases"][lease_id]
        task["active_lease_id"] = None
        task["status"] = "failed"
        task["updated_at"] = _iso(current)
        digest = hashlib.sha256(("expired:" + lease_id).encode()).hexdigest()
        receipt = {
            "lease_id": lease_id, "task_id": task["task_id"],
            "owner": lease["owner"], "run_id": lease["run_id"],
            "base_sha": base_sha, "status": "expired",
            "attempt": lease["attempt"], "evidence_sha256": digest,
            "recorded_at": _iso(current),
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "source_workflow": source_workflow,
            "source_repository": source_repository,
            "recovery_ai_hold": {
                "decision": "HOLD", "reason_code": "worker_lease_expired",
                "fingerprint": digest, "requires_human": True,
                "retry_authorized": False, "resume_authorized": False,
                "hold_clear_authorized": False, "execution_authorized": False,
                "patch_authorized": False, "merge_deploy_authorized": False,
            },
        }
        for key in (
            "recovery_parent_task_id", "recovery_source_lease_id",
            "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
            "recovery_evidence_sha256", "recovery_queue_revision",
            "recovery_queue_ref_sha", "recovery_human_approved_readmission",
        ):
            if key in lease:
                receipt[key] = lease[key]
        result["results"].append(receipt)
    result["revision"] += 1
    validate_state(result)
    return result



def consume_recovery_retry_approval(
    state, *, expected_revision, approval, failed_receipt,
    approval_verifier, receipt_verifier, now=None,
):
    """CAS-consume one signed retry approval and quarantine the task for review."""
    current = _time(now)
    result = _cas(state, expected_revision)
    if not isinstance(approval, dict) or not isinstance(failed_receipt, dict):
        raise MultiLeaseError("retry_authorization_input_invalid")
    if not callable(approval_verifier) or not callable(receipt_verifier):
        raise MultiLeaseError("retry_authorization_verifiers_required")
    approval_id, nonce = approval.get("approval_id"), approval.get("nonce")
    if not isinstance(approval_id, str) or not approval_id or not isinstance(nonce, str) or not nonce:
        raise MultiLeaseError("retry_authorization_identity_invalid")
    consumed = result.setdefault("consumed_retry_approvals", [])
    if any(row.get("approval_id") == approval_id or row.get("nonce") == nonce for row in consumed):
        raise MultiLeaseError("retry_authorization_replayed")
    try:
        if approval_verifier(copy.deepcopy(approval), copy.deepcopy(failed_receipt)) is not True:
            raise MultiLeaseError("retry_approval_signature_rejected")
        if receipt_verifier(copy.deepcopy(failed_receipt)) is not True:
            raise MultiLeaseError("retry_receipt_signature_rejected")
    except MultiLeaseError:
        raise
    except Exception:
        raise MultiLeaseError("retry_authorization_verification_failed") from None

    task_id = approval.get("task_id")
    task = next((row for row in result["tasks"] if row.get("task_id") == task_id), None)
    if not isinstance(task, dict) or task.get("status") != "failed":
        raise MultiLeaseError("retry_task_not_failed")
    if task.get("active_lease_id") is not None:
        raise MultiLeaseError("retry_task_has_active_lease")
    if task["attempts"] >= task["max_attempts"]:
        raise MultiLeaseError("retry_attempt_limit_reached")
    if approval.get("proposed_retry_attempt") != task["attempts"] + 1:
        raise MultiLeaseError("retry_attempt_sequence_mismatch")
    if approval.get("base_sha") != task.get("base_sha"):
        raise MultiLeaseError("retry_base_sha_mismatch")
    if approval.get("allowed_paths") != task.get("allowed_paths"):
        raise MultiLeaseError("retry_allowed_paths_mismatch")

    latest = next((row for row in reversed(result["results"])
                   if row.get("task_id") == task_id), None)
    if (latest is None or latest.get("lease_id") != failed_receipt.get("lease_id")
            or latest.get("evidence_sha256") != failed_receipt.get("evidence_sha256")
            or latest.get("status") != failed_receipt.get("status")):
        raise MultiLeaseError("retry_receipt_not_latest")
    if latest.get("status") not in {"failed", "expired"}:
        raise MultiLeaseError("retry_receipt_not_failure")
    if (approval.get("failed_receipt_sha256") != latest.get("evidence_sha256")
            or not isinstance(latest.get("evidence_sha256"), str)
            or len(latest["evidence_sha256"]) != 64
            or any(ch not in "0123456789abcdef" for ch in latest["evidence_sha256"])):
        raise MultiLeaseError("retry_failed_receipt_digest_mismatch")
    provenance_fields = (
        ("source_run_id", "source_run_id"),
        ("source_run_attempt", "source_run_attempt"),
        ("source_workflow", "workflow"),
        ("source_repository", "repository"),
    )
    for receipt_field, approval_field in provenance_fields:
        if receipt_field in latest and approval.get(approval_field) != latest.get(receipt_field):
            raise MultiLeaseError("retry_source_provenance_mismatch")

    consumed.append({
        "approval_id": approval_id, "nonce": nonce, "task_id": task_id,
        "failed_receipt_sha256": latest["evidence_sha256"],
        "proposed_retry_attempt": approval["proposed_retry_attempt"],
        "consumed_at": _iso(current),
    })
    # Do not make this task claimable: no worker dispatch is part of approval consumption.
    # A separate reviewed admission must explicitly move it back to queued.
    task["status"] = "review_pending"
    task["updated_at"] = _iso(current)
    result["revision"] += 1
    validate_state(result)
    return result
