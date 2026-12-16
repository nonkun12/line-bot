"""Reconcile exactly three task-scoped independent REA verifier results.

The helper is an orchestration boundary only: it accepts pre-dispatched candidate
identities, waits through an injected verifier, and emits receipts for the existing
fail-closed finalizer. It never publishes refs, dispatches workflows, or grants
patch/merge/deploy/HOLD authority.
"""
from __future__ import annotations

import re
from typing import Any, Callable

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_TASK = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")
_BRANCH = re.compile(r"^rea-candidate/([1-9][0-9]{0,19})/([a-z0-9][a-z0-9._-]{2,99})$")


class ThreeWorkerREAError(ValueError):
    """The three-worker REA handoff is incomplete or ambiguous."""


def reconcile_three_worker_rea(
    *,
    candidates: list[dict[str, Any]],
    dispatched_after: dict[str, str],
    waiter: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Wait for and bind exactly one successful REA result to each candidate."""
    if not isinstance(candidates, list) or len(candidates) != 3:
        raise ThreeWorkerREAError("exactly_three_candidates_required")
    if not isinstance(dispatched_after, dict) or not callable(waiter):
        raise ThreeWorkerREAError("rea_wait_configuration_invalid")

    by_task: dict[str, dict[str, Any]] = {}
    seen_branches: set[str] = set()
    seen_shas: set[str] = set()
    source_run_ids: set[str] = set()
    for row in candidates:
        if not isinstance(row, dict):
            raise ThreeWorkerREAError("candidate_row_invalid")
        task_id, branch, sha = row.get("task_id"), row.get("candidate_branch"), row.get("candidate_sha")
        match = _BRANCH.fullmatch(branch) if isinstance(branch, str) else None
        if not isinstance(task_id, str) or not _TASK.fullmatch(task_id):
            raise ThreeWorkerREAError("candidate_task_id_invalid")
        if match is None or match.group(2) != task_id:
            raise ThreeWorkerREAError("candidate_branch_task_mismatch")
        if not isinstance(sha, str) or not _SHA40.fullmatch(sha):
            raise ThreeWorkerREAError("candidate_sha_invalid")
        if task_id in by_task or branch in seen_branches or sha in seen_shas:
            raise ThreeWorkerREAError("candidate_identity_reused")
        source_run_ids.add(match.group(1))
        by_task[task_id] = row
        seen_branches.add(branch)
        seen_shas.add(sha)

    if len(source_run_ids) != 1:
        raise ThreeWorkerREAError("candidate_source_run_mismatch")
    if set(dispatched_after) != set(by_task):
        raise ThreeWorkerREAError("dispatch_timestamp_task_set_mismatch")

    verified: dict[str, dict[str, Any]] = {}
    run_ids: set[int] = set()
    for task_id in sorted(by_task):
        candidate = by_task[task_id]
        timestamp = dispatched_after[task_id]
        if not isinstance(timestamp, str) or not timestamp:
            raise ThreeWorkerREAError("dispatch_timestamp_invalid")
        try:
            receipt = waiter(
                expected_sha=candidate["candidate_sha"],
                expected_branch=candidate["candidate_branch"],
                dispatched_after=timestamp,
            )
        except Exception:
            raise ThreeWorkerREAError("rea_wait_failed") from None
        if not isinstance(receipt, dict) or receipt.get("status") != "VERIFIED_PENDING_REVIEW":
            raise ThreeWorkerREAError("rea_not_verified:" + task_id)
        if (
            receipt.get("candidate_sha") != candidate["candidate_sha"]
            or receipt.get("candidate_branch") != candidate["candidate_branch"]
            or type(receipt.get("verification_run_id")) is not int
            or receipt["verification_run_id"] <= 0
        ):
            raise ThreeWorkerREAError("rea_identity_mismatch:" + task_id)
        for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "merge_deploy_authorized", "recovery_ai_resume_authorized",
        ):
            if receipt.get(key) is not False:
                raise ThreeWorkerREAError("rea_authority_flag_not_false:" + key)
        run_id = receipt["verification_run_id"]
        if run_id in run_ids:
            raise ThreeWorkerREAError("rea_verification_run_reused")
        run_ids.add(run_id)
        verified[task_id] = receipt

    return {
        "status": "THREE_WORKER_REA_VERIFIED_PENDING_FINALIZATION",
        "rea_results": verified,
        "task_ids": sorted(verified),
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
