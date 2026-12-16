"""Bind a completed three-worker runtime receipt to the candidate planner.

This is a pure bridge. It creates no approvals, queue state, refs, dispatches,
patch applications, merges, or deployments.
"""
from __future__ import annotations

from typing import Any

from scripts.orca_multi_lease_candidate_plan import (
    CandidatePlanError,
    build_three_worker_candidate_plan,
)


class ThreeWorkerCandidatePipelineError(ValueError):
    """The runtime result cannot enter signed candidate publication preflight."""


def build_candidate_plan_from_runtime(
    *,
    runtime_result: dict[str, Any],
    catalog: dict[str, Any],
    source_run_id: int,
    base_sha: str,
) -> dict[str, Any]:
    if not isinstance(runtime_result, dict):
        raise ThreeWorkerCandidatePipelineError("runtime_result_invalid")
    if runtime_result.get("status") != "FINISHED_WITH_ISOLATED_RESULTS":
        raise ThreeWorkerCandidatePipelineError("runtime_not_finished_with_isolated_results")
    if type(runtime_result.get("claimed")) is not int or runtime_result["claimed"] != 3:
        raise ThreeWorkerCandidatePipelineError("exactly_three_claimed_workers_required")
    for key in ("execution_authorized", "patch_authorized", "merge_deploy_authorized"):
        if runtime_result.get(key) is not False:
            raise ThreeWorkerCandidatePipelineError("runtime_authority_flag_not_false:" + key)
    workers = runtime_result.get("workers")
    if not isinstance(workers, dict) or len(workers) != 3:
        raise ThreeWorkerCandidatePipelineError("exactly_three_worker_receipts_required")
    try:
        return build_three_worker_candidate_plan(
            worker_results=workers,
            catalog=catalog,
            source_run_id=source_run_id,
            base_sha=base_sha,
        )
    except CandidatePlanError as exc:
        raise ThreeWorkerCandidatePipelineError("candidate_plan_rejected:" + str(exc)) from None
