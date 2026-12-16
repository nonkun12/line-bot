from __future__ import annotations

import pytest

from scripts.orca_three_worker_rea_handoff import (
    ThreeWorkerREAError,
    reconcile_three_worker_rea,
)


def _candidates():
    return [
        {
            "task_id": f"task-{n:02d}",
            "candidate_branch": f"rea-candidate/12345/task-{n:02d}",
            "candidate_sha": f"{n:040x}",
        }
        for n in range(1, 4)
    ]


def _waiter(**kwargs):
    return {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": kwargs["expected_sha"],
        "candidate_branch": kwargs["expected_branch"],
        "verification_run_id": int(kwargs["expected_sha"][-2:], 16) + 900,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }


def test_reconciles_exactly_three_distinct_task_scoped_rea_results():
    candidates = _candidates()
    result = reconcile_three_worker_rea(
        candidates=candidates,
        dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in candidates},
        waiter=_waiter,
    )
    assert result["status"] == "THREE_WORKER_REA_VERIFIED_PENDING_FINALIZATION"
    assert result["task_ids"] == ["task-01", "task-02", "task-03"]
    assert len(result["rea_results"]) == 3
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_rejects_mixed_source_run_ids_before_waiting():
    rows = _candidates()
    rows[2]["candidate_branch"] = "rea-candidate/67890/task-03"
    called = []
    with pytest.raises(ThreeWorkerREAError, match="candidate_source_run_mismatch"):
        reconcile_three_worker_rea(
            candidates=rows,
            dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in rows},
            waiter=lambda **kwargs: called.append(kwargs),
        )
    assert called == []


def test_rejects_missing_or_extra_candidate_before_waiting():
    called = []
    with pytest.raises(ThreeWorkerREAError, match="exactly_three_candidates_required"):
        reconcile_three_worker_rea(
            candidates=_candidates()[:2],
            dispatched_after={},
            waiter=lambda **kwargs: called.append(kwargs),
        )
    assert called == []


def test_rejects_branch_task_mismatch_before_waiting():
    rows = _candidates()
    rows[0]["candidate_branch"] = "rea-candidate/12345/task-99"
    with pytest.raises(ThreeWorkerREAError, match="candidate_branch_task_mismatch"):
        reconcile_three_worker_rea(
            candidates=rows,
            dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in rows},
            waiter=_waiter,
        )


def test_rejects_one_failed_rea_result_without_emitting_partial_handoff():
    rows = _candidates()

    def waiter(**kwargs):
        if kwargs["expected_sha"] == rows[1]["candidate_sha"]:
            return {"status": "BLOCKED", "reason_code": "verification_failed"}
        return _waiter(**kwargs)

    with pytest.raises(ThreeWorkerREAError, match="rea_not_verified:task-02"):
        reconcile_three_worker_rea(
            candidates=rows,
            dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in rows},
            waiter=waiter,
        )


def test_rejects_sha_branch_run_id_or_authority_mismatch():
    rows = _candidates()

    def wrong_sha(**kwargs):
        receipt = _waiter(**kwargs)
        receipt["candidate_sha"] = "f" * 40
        return receipt

    with pytest.raises(ThreeWorkerREAError, match="rea_identity_mismatch"):
        reconcile_three_worker_rea(
            candidates=rows,
            dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in rows},
            waiter=wrong_sha,
        )

    def unsafe(**kwargs):
        receipt = _waiter(**kwargs)
        receipt["patch_authorized"] = True
        return receipt

    with pytest.raises(ThreeWorkerREAError, match="rea_authority_flag_not_false"):
        reconcile_three_worker_rea(
            candidates=rows,
            dispatched_after={row["task_id"]: "2026-12-16T14:00:00Z" for row in rows},
            waiter=unsafe,
        )
