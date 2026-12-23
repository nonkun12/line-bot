"""CAS-backed concurrent execution bridge for up to three Orca Goal Runtime workers.

Claims are committed once before execution. Each worker gets a caller-provisioned,
unique worktree and isolated Goal Runtime state/results paths. Worker failures are
recorded independently; no task is automatically re-executed or merged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import PurePosixPath
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from scripts.orca_multi_lease_queue import (
    MultiLeaseError, claim_batch, complete_lease, fail_lease,
    release_claimed_lease, logical_task_id,
)
from scripts.orca_worker_bridge import resolve_claimed_instruction, validate_worker_receipt
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict


class MultiLeaseRuntimeError(RuntimeError):
    """The parallel queue could not safely claim or finalize work."""


def _safe_failure_reason_code(exc: Exception) -> str:
    """Expose only repository-style error codes, never arbitrary exception text."""
    message = str(exc)
    if re.fullmatch(r"[a-z][a-z0-9_]{2,79}", message):
        return message
    return "unclassified"


class RecoveryHoldChanged(MultiLeaseRuntimeError):
    """A fresh Recovery AI check rejected a claimed task before worker start."""


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _transition(store, lease: dict, evidence_sha256: str, *, success: bool,
                now=None, max_cas_attempts: int = 3) -> None:
    """Commit one already-executed lease transition; never rerun worker code."""
    for attempt in range(max_cas_attempts):
        ref_sha, state = store.load()
        try:
            if success:
                updated = complete_lease(
                    state, expected_revision=state["revision"],
                    lease_id=lease["lease_id"], owner=lease["owner"],
                    run_id=lease["run_id"], base_sha=lease["base_sha"],
                    evidence_sha256=evidence_sha256, now=now,
                )
            else:
                updated = fail_lease(
                    state, expected_revision=state["revision"],
                    lease_id=lease["lease_id"], owner=lease["owner"],
                    run_id=lease["run_id"], base_sha=lease["base_sha"],
                    evidence_sha256=evidence_sha256, retryable=False, now=now,
                )
        except MultiLeaseError:
            # An ambiguous prior commit may already have recorded this exact receipt.
            existing = next(
                (row for row in state["results"] if row.get("lease_id") == lease["lease_id"]),
                None,
            )
            expected_status = "completed" if success else "failed"
            if existing and existing.get("status") == expected_status and existing.get("evidence_sha256") == evidence_sha256:
                return
            raise
        try:
            store.commit(expected_ref_sha=ref_sha, new_state=updated)
            return
        except MultiLeaseStateConflict:
            if attempt + 1 == max_cas_attempts:
                raise
            # Safe: only the idempotent queue transition is retried, never the worker.
    raise MultiLeaseRuntimeError("lease_transition_cas_exhausted")


def _release_claim(store, lease: dict[str, Any], *, reason: str, now=None,
                   max_cas_attempts: int = 3) -> None:
    """Release a pre-worker claim without consuming an execution attempt."""
    for attempt in range(max_cas_attempts):
        ref_sha, state = store.load()
        try:
            updated = release_claimed_lease(
                state, expected_revision=state["revision"],
                lease_id=lease["lease_id"], owner=lease["owner"],
                run_id=lease["run_id"], base_sha=lease["base_sha"],
                reason=reason, now=now,
            )
        except MultiLeaseError:
            released = any(
                row.get("lease_id") == lease["lease_id"]
                for row in state.get("lease_releases", [])
                if isinstance(row, dict)
            )
            if released:
                return
            raise
        try:
            store.commit(expected_ref_sha=ref_sha, new_state=updated)
            return
        except MultiLeaseStateConflict:
            if attempt + 1 == max_cas_attempts:
                raise
    raise MultiLeaseRuntimeError("lease_release_cas_exhausted")


def _patch_envelope(receipt: dict[str, Any], allowed_paths: list[str]) -> dict[str, Any] | None:
    encoded = receipt.get("patch_base64")
    digest = receipt.get("patch_sha256")
    changed = receipt.get("changed_paths")
    if encoded is None and digest is None and changed is None:
        return None
    if not isinstance(encoded, str) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise MultiLeaseRuntimeError("worker_patch_envelope_invalid")
    try:
        patch = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        raise MultiLeaseRuntimeError("worker_patch_encoding_invalid") from None
    if len(patch) > 1_000_000 or hashlib.sha256(patch).hexdigest() != digest:
        raise MultiLeaseRuntimeError("worker_patch_digest_or_size_invalid")
    if not isinstance(changed, list) or any(not isinstance(path, str) for path in changed):
        raise MultiLeaseRuntimeError("worker_changed_paths_invalid")
    for path in changed:
        candidate = PurePosixPath(path)
        if (candidate.is_absolute() or ".." in candidate.parts or "\\" in path
                or not any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in allowed_paths)):
            raise MultiLeaseRuntimeError("worker_patch_scope_invalid")
    return {"patch_base64": encoded, "patch_sha256": digest, "changed_paths": sorted(changed)}


def _provisional_result(task: dict[str, Any], receipt: Any) -> dict[str, Any] | None:
    """Recognize the existing Goal Runtime provisional REA hold without finalizing its lease."""
    if not isinstance(receipt, dict):
        return None
    result = receipt.get("result")
    if not isinstance(result, dict) or result.get("status") != "BLOCKED":
        return None
    if (
        result.get("finalization_state") != "PROVISIONAL"
        or result.get("failure_reason") != "rea_artifact_hold"
    ):
        return None
    if (
        receipt.get("task_id") != task.get("task_id")
        or receipt.get("base_sha") != task.get("base_sha")
        or receipt.get("instruction_sha256") != task.get("instruction_sha256")
        or receipt.get("allowed_paths") != task.get("allowed_paths")
        or result.get("task_id") != task.get("task_id")
        or result.get("base_sha") != task.get("base_sha")
        or result.get("orca_lease") != task.get("orca_lease")
    ):
        raise MultiLeaseRuntimeError("provisional_receipt_identity_mismatch")
    produced_sha = result.get("produced_sha")
    nonce = result.get("run_nonce")
    if not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        raise MultiLeaseRuntimeError("provisional_candidate_sha_invalid")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise MultiLeaseRuntimeError("provisional_run_nonce_invalid")
    return {"produced_sha": produced_sha, "run_nonce": nonce}


def run_parallel(
    *,
    store,
    workers: list[dict[str, str]],
    catalog: dict[str, Any],
    expected_base_sha: str,
    approval_verifier: Callable,
    worker_factory: Callable,
    max_workers: int = 3,
    lease_seconds: int = 900,
    now=None,
    receipt_validator: Callable = validate_worker_receipt,
    recovery_hold_validator: Callable | None = None,
) -> dict[str, Any]:
    """Claim up to three tasks atomically, then execute them concurrently.

    worker_factory(task, lease, instruction, allowed_paths) must return an
    object exposing run_claimed_task(task=..., instruction=..., allowed_paths=...).
    It must bind that worker to a unique worktree and unique Goal Runtime files.
    """
    if not 1 <= max_workers <= 3 or len(workers) != max_workers:
        raise MultiLeaseRuntimeError("exact_worker_count_required")
    if len({(w.get("owner"), w.get("run_id")) for w in workers}) != len(workers):
        raise MultiLeaseRuntimeError("worker_identity_reused")
    # Recovery AI is a mandatory claim-layer gate. Optional callbacks allowed
    # direct callers to bypass the same HOLD protection used by the adapter.
    if not callable(recovery_hold_validator):
        raise MultiLeaseRuntimeError("recovery_ai_hold_validator_required")

    ref_sha, state = store.load()
    resolved: dict[str, tuple[str, list[str]]] = {}

    def validate_task(task):
        # Recheck the canonical Recovery AI snapshot as part of the atomic
        # claim preflight; a HOLD must block before any worker is constructed.
        try:
            allowed = recovery_hold_validator(dict(task))
        except Exception:
            allowed = False
        if allowed is not True:
            raise MultiLeaseRuntimeError("recovery_ai_hold_or_state_unavailable")
        instruction, paths = resolve_claimed_instruction(
            task, catalog, expected_base_sha=expected_base_sha,
        )
        resolved[task["task_id"]] = (instruction, paths)
        return True

    try:
        claimed_state, leases = claim_batch(
            state, expected_revision=state["revision"], workers=workers,
            approval_verifier=approval_verifier, task_validator=validate_task,
            max_claims=max_workers, lease_seconds=lease_seconds, now=now,
        )
        store.commit(expected_ref_sha=ref_sha, new_state=claimed_state)
    except MultiLeaseStateConflict:
        raise MultiLeaseRuntimeError("claim_cas_conflict_no_workers_started") from None
    except Exception as exc:
        raise MultiLeaseRuntimeError("claim_rejected:" + type(exc).__name__) from None

    task_by_id = {task["task_id"]: task for task in claimed_state["tasks"]}
    output: dict[str, dict[str, Any]] = {}

    def execute(lease):
        task = dict(task_by_id[lease["task_id"]])
        instruction, paths = resolved[task["task_id"]]
        task["orca_lease"] = {
            "lease_id": lease["lease_id"], "owner": lease["owner"],
            "run_id": lease["run_id"], "expires_at": lease["expires_at"],
        }
        # Revalidate after the queue claim and immediately before constructing
        # a worker, so a newly written HOLD cannot use a stale preflight result.
        try:
            still_allowed = recovery_hold_validator(dict(task))
        except Exception:
            still_allowed = False
        if still_allowed is not True:
            raise RecoveryHoldChanged("recovery_ai_hold_changed_before_worker_start")
        worker = worker_factory(task, lease, instruction, paths)
        callback = getattr(worker, "run_claimed_task", None)
        if not callable(callback):
            raise MultiLeaseRuntimeError("worker_factory_returned_invalid_worker")
        receipt = callback(task=task, instruction=instruction, allowed_paths=paths)
        provisional = _provisional_result(task, receipt)
        result = provisional if provisional is not None else receipt_validator(task, receipt)
        return receipt, result

    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="orca-goal") as pool:
        futures = {pool.submit(execute, lease): lease for lease in leases}
        for future in as_completed(futures):
            lease = futures[future]
            task_id = lease["task_id"]
            try:
                receipt, result = future.result()
                provisional = _provisional_result(task_by_id[task_id] | {
                    "orca_lease": {
                        "lease_id": lease["lease_id"], "owner": lease["owner"],
                        "run_id": lease["run_id"], "expires_at": lease["expires_at"],
                    }
                }, receipt)
                patch = _patch_envelope(receipt, resolved[task_id][1])
                if provisional is not None:
                    if patch is None:
                        raise MultiLeaseRuntimeError("provisional_patch_missing")
                    # Keep the lease active for a separately verified REA handoff.
                    # It expires under the queue's normal lease policy if no handoff occurs.
                    output[task_id] = {
                        "status": "PROVISIONAL_PENDING_REA",
                        "lease_id": lease["lease_id"],
                        "logical_task_id": logical_task_id(task_by_id[task_id]),
                        **provisional,
                        **patch,
                        "rea_verification_required": True,
                        "execution_authorized": False,
                        "patch_authorized": False,
                        "merge_deploy_authorized": False,
                    }
                    continue
                digest = _digest(receipt)
                is_task_failure = result.get("status") in {"FAIL", "TIMEOUT"}
                _transition(store, lease, digest, success=not is_task_failure, now=now)
                lease_binding = {
                    "lease_id": lease["lease_id"], "owner": lease["owner"],
                    "run_id": lease["run_id"], "expires_at": lease["expires_at"],
                }
                output[task_id] = {
                    "status": "FAILED" if is_task_failure else "REVIEW_PENDING",
                    "lease_id": lease["lease_id"],
                    "run_id": lease["run_id"],
                    "logical_task_id": logical_task_id(task_by_id[task_id]),
                    "result_status": result["status"], "produced_sha": result["produced_sha"],
                    "evidence_sha256": digest,
                    **({
                        "orca_lease": lease_binding,
                        "task_result": result,
                        "recovery_ai_state": receipt.get("recovery_ai_state"),
                    } if is_task_failure else {}),
                    **(patch or {}),
                }
            except Exception as exc:
                if isinstance(exc, RecoveryHoldChanged):
                    try:
                        _release_claim(
                            store, lease, reason="recovery_ai_hold_changed_before_worker_start",
                            now=now,
                        )
                        output[task_id] = {
                            "status": "BLOCKED_HOLD",
                            "lease_id": lease["lease_id"],
                            "failure_type": type(exc).__name__,
                            "attempt_consumed": False,
                        }
                    except Exception as release_exc:
                        output[task_id] = {
                            "status": "QUARANTINED",
                            "lease_id": lease["lease_id"],
                            "failure_type": type(exc).__name__,
                            "finalization_failure": type(release_exc).__name__,
                        }
                    continue
                # Failure evidence is deterministic and contains no raw model output.
                failure = _digest({
                    "lease_id": lease["lease_id"], "task_id": task_id,
                    "failure_type": type(exc).__name__,
                })
                try:
                    _transition(store, lease, failure, success=False, now=now)
                    output[task_id] = {
                        "status": "FAILED", "lease_id": lease["lease_id"],
                        "failure_type": type(exc).__name__,
                        "failure_reason_code": _safe_failure_reason_code(exc),
                    }
                except Exception as finalize_exc:
                    output[task_id] = {
                        "status": "QUARANTINED", "lease_id": lease["lease_id"],
                        "failure_type": type(exc).__name__,
                        "failure_reason_code": _safe_failure_reason_code(exc),
                        "finalization_failure": type(finalize_exc).__name__,
                        "finalization_failure_reason_code": _safe_failure_reason_code(finalize_exc),
                    }
    return {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": len(leases),
        "workers": output,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
