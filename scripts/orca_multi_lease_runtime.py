"""CAS-backed concurrent execution bridge for up to three Orca Goal Runtime workers.

Claims are committed once before execution. Each worker gets a caller-provisioned,
unique worktree and isolated Goal Runtime state/results paths. Worker failures are
recorded independently; no task is automatically re-executed or merged.
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from scripts.orca_multi_lease_queue import (
    MultiLeaseError, claim_batch, complete_lease, fail_lease,
)
from scripts.orca_worker_bridge import resolve_claimed_instruction, validate_worker_receipt
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict


class MultiLeaseRuntimeError(RuntimeError):
    """The parallel queue could not safely claim or finalize work."""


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

    ref_sha, state = store.load()
    resolved: dict[str, tuple[str, list[str]]] = {}

    def validate_task(task):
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
        worker = worker_factory(task, lease, instruction, paths)
        callback = getattr(worker, "run_claimed_task", None)
        if not callable(callback):
            raise MultiLeaseRuntimeError("worker_factory_returned_invalid_worker")
        receipt = callback(task=task, instruction=instruction, allowed_paths=paths)
        result = receipt_validator(task, receipt)
        return receipt, result

    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="orca-goal") as pool:
        futures = {pool.submit(execute, lease): lease for lease in leases}
        for future in as_completed(futures):
            lease = futures[future]
            task_id = lease["task_id"]
            try:
                receipt, result = future.result()
                digest = _digest(receipt)
                _transition(store, lease, digest, success=True, now=now)
                output[task_id] = {
                    "status": "REVIEW_PENDING", "lease_id": lease["lease_id"],
                    "result_status": result["status"], "produced_sha": result["produced_sha"],
                    "evidence_sha256": digest,
                }
            except Exception as exc:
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
                    }
                except Exception as finalize_exc:
                    output[task_id] = {
                        "status": "QUARANTINED", "lease_id": lease["lease_id"],
                        "failure_type": type(exc).__name__,
                        "finalization_failure": type(finalize_exc).__name__,
                    }
    return {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": len(leases),
        "workers": output,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
