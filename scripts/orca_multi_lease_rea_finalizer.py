"""Finalize exactly three provisional Orca leases after exact independent REA passes.

This module records verified evidence as review_pending only. It never applies
patches, clears HOLD, resumes tasks, merges, or deploys.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from scripts.orca_multi_lease_queue import complete_lease
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict


class MultiLeaseREAFinalizationError(ValueError):
    """A three-worker REA handoff is incomplete or mismatched."""


_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_BRANCH = re.compile(r"^rea-candidate/[0-9]+/[a-z0-9][a-z0-9._-]{2,99}$")


def _evidence_digest(task_id: str, worker: dict[str, Any], rea: dict[str, Any]) -> str:
    evidence = {
        "schema_version": 1,
        "task_id": task_id,
        "lease_id": worker["lease_id"],
        "produced_sha": worker["produced_sha"],
        "patch_sha256": worker["patch_sha256"],
        "candidate_sha": rea["candidate_sha"],
        "candidate_branch": rea["candidate_branch"],
        "verification_run_id": rea["verification_run_id"],
        "rea_status": rea["status"],
    }
    return hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _validate_pair(task_id: str, worker: Any, rea: Any) -> str:
    if not isinstance(task_id, str) or not task_id.strip():
        raise MultiLeaseREAFinalizationError("task_id_invalid")
    if not isinstance(worker, dict) or worker.get("status") != "PROVISIONAL_PENDING_REA":
        raise MultiLeaseREAFinalizationError("worker_not_provisional_pending_rea")
    if not isinstance(rea, dict) or rea.get("status") != "VERIFIED_PENDING_REVIEW":
        raise MultiLeaseREAFinalizationError("rea_not_verified_pending_review")
    lease_id = worker.get("lease_id")
    produced_sha = worker.get("produced_sha")
    patch_sha = worker.get("patch_sha256")
    if not isinstance(lease_id, str) or not _SHA64.fullmatch(lease_id):
        raise MultiLeaseREAFinalizationError("lease_id_invalid")
    if not isinstance(produced_sha, str) or not _SHA40.fullmatch(produced_sha):
        raise MultiLeaseREAFinalizationError("produced_sha_invalid")
    if not isinstance(patch_sha, str) or not _SHA64.fullmatch(patch_sha):
        raise MultiLeaseREAFinalizationError("patch_sha256_invalid")
    candidate_sha = rea.get("candidate_sha")
    branch = rea.get("candidate_branch")
    run_id = rea.get("verification_run_id")
    if not isinstance(candidate_sha, str) or not _SHA40.fullmatch(candidate_sha):
        raise MultiLeaseREAFinalizationError("rea_candidate_sha_invalid")
    if not isinstance(branch, str) or not _BRANCH.fullmatch(branch):
        raise MultiLeaseREAFinalizationError("rea_candidate_branch_invalid")
    if type(run_id) is not int or run_id <= 0:
        raise MultiLeaseREAFinalizationError("rea_verification_run_id_invalid")
    for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "merge_deploy_authorized", "recovery_ai_resume_authorized",
    ):
        if rea.get(key) is not False:
            raise MultiLeaseREAFinalizationError("rea_authority_flag_not_false:" + key)
    return _evidence_digest(task_id, worker, rea)


def _already_finalized(state: dict, task_id: str, lease_id: str, digest: str) -> bool:
    task = next((row for row in state["tasks"] if row.get("task_id") == task_id), None)
    if not isinstance(task, dict) or task.get("status") != "review_pending" or task.get("active_lease_id") is not None:
        return False
    return any(
        row.get("task_id") == task_id
        and row.get("lease_id") == lease_id
        and row.get("status") == "completed"
        and row.get("evidence_sha256") == digest
        for row in state["results"]
    )


def _commit_one(store, task_id: str, worker: dict[str, Any], digest: str) -> None:
    lease_id = worker["lease_id"]
    for attempt in range(3):
        ref_sha, state = store.load()
        if _already_finalized(state, task_id, lease_id, digest):
            return
        lease = state.get("leases", {}).get(lease_id)
        task = next((row for row in state.get("tasks", []) if row.get("task_id") == task_id), None)
        if not isinstance(lease, dict) or not isinstance(task, dict):
            raise MultiLeaseREAFinalizationError("active_lease_or_task_missing")
        if (
            lease.get("task_id") != task_id
            or task.get("status") != "leased"
            or task.get("active_lease_id") != lease_id
            or lease.get("base_sha") != task.get("base_sha")
        ):
            raise MultiLeaseREAFinalizationError("active_lease_identity_mismatch")
        updated = complete_lease(
            state,
            expected_revision=state["revision"],
            lease_id=lease_id,
            owner=lease["owner"],
            run_id=lease["run_id"],
            base_sha=lease["base_sha"],
            evidence_sha256=digest,
        )
        try:
            store.commit(expected_ref_sha=ref_sha, new_state=updated)
            return
        except MultiLeaseStateConflict:
            if attempt == 2:
                raise MultiLeaseREAFinalizationError("rea_finalization_cas_exhausted") from None
    raise MultiLeaseREAFinalizationError("rea_finalization_cas_exhausted")


def finalize_three_workers(
    *, store, worker_results: dict[str, Any], rea_results: dict[str, Any],
) -> dict[str, Any]:
    """Validate all three exact REA receipts before moving any lease to review_pending."""
    if not isinstance(worker_results, dict) or not isinstance(rea_results, dict):
        raise MultiLeaseREAFinalizationError("handoff_collections_invalid")
    if len(worker_results) != 3 or set(worker_results) != set(rea_results):
        raise MultiLeaseREAFinalizationError("exact_three_matching_results_required")
    prepared = {
        task_id: _validate_pair(task_id, worker_results[task_id], rea_results[task_id])
        for task_id in sorted(worker_results)
    }
    # Validate every active lease before the first durable transition.
    _, initial = store.load()
    for task_id in prepared:
        worker = worker_results[task_id]
        lease = initial.get("leases", {}).get(worker["lease_id"])
        task = next((row for row in initial.get("tasks", []) if row.get("task_id") == task_id), None)
        if _already_finalized(initial, task_id, worker["lease_id"], prepared[task_id]):
            continue
        if (
            not isinstance(lease, dict) or not isinstance(task, dict)
            or lease.get("task_id") != task_id
            or task.get("status") != "leased"
            or task.get("active_lease_id") != worker["lease_id"]
        ):
            raise MultiLeaseREAFinalizationError("three_worker_lease_preflight_failed")
    finalized = []
    for task_id in sorted(prepared):
        _commit_one(store, task_id, worker_results[task_id], prepared[task_id])
        finalized.append(task_id)
    return {
        "status": "THREE_WORKERS_VERIFIED_PENDING_REVIEW",
        "task_ids": finalized,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
