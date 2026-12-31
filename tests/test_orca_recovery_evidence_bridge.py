import copy

import pytest

from scripts.orca_recovery_evidence_bridge import (
    RecoveryEvidenceBridgeError,
    build_recovery_hold,
)


def _evidence():
    receipt = {
        "task_id": "task-1", "lease_id": "lease-1", "status": "failed",
        "attempt": 1, "source_run_id": "700001", "source_run_attempt": 2,
        "base_sha": "a" * 40, "evidence_sha256": "b" * 64,
        "recovery_ai_hold": {
            "decision": "HOLD", "reason_code": "worker_failure_receipt",
            "fingerprint": "b" * 64, "requires_human": True,
            "retry_authorized": False, "resume_authorized": False,
            "hold_clear_authorized": False, "execution_authorized": False,
            "patch_authorized": False, "merge_deploy_authorized": False,
        },
    }
    return {
        "schema_version": 1,
        "source": {
            "repository": "nonkun12/line-bot", "run_id": "700001",
            "run_attempt": 2,
            "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
            "base_sha": "a" * 40,
        },
        "queue": {
            "branch": "orca-state", "path": "state/multi-lease-queue.json",
            "ref_sha": "c" * 40, "revision": 19,
        },
        "results": [receipt],
        "execution_authorized": False, "retry_authorized": False,
        "hold_clear_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


def test_bridge_converts_exact_failed_receipt_to_read_only_recovery_hold():
    result = build_recovery_hold(
        _evidence(), repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["failed_receipts"][0]["task_id"] == "task-1"
    assert result["requires_human"] is True
    for key in ("retry_authorized", "resume_authorized", "hold_clear_authorized",
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"):
        assert result[key] is False


def test_bridge_routes_expired_lease_to_pre_execution_hold_without_worker_failure():
    evidence = _evidence()
    row = evidence["results"][0]
    row["status"] = "expired"
    row["recovery_ai_hold"] = {
        "decision": "HOLD", "reason_code": "worker_lease_expired",
        "fingerprint": row["evidence_sha256"], "requires_human": True,
        "retry_authorized": False, "resume_authorized": False,
        "hold_clear_authorized": False, "execution_authorized": False,
        "patch_authorized": False, "merge_deploy_authorized": False,
    }
    evidence["worker_outcomes"] = {}
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "PRE_EXECUTION_BLOCKED"
    assert result["requires_human"] is True
    assert result["failed_receipts"] == []
    assert result["pre_execution_blocks"][0]["worker_execution_proven"] is False
    assert result["pre_execution_blocks"][0]["reason_code"] == "worker_lease_expired"
    for key in ("retry_authorized", "resume_authorized", "hold_clear_authorized",
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"):
        assert result[key] is False


@pytest.mark.parametrize("field,value", [
    ("run_id", "700002"), ("run_attempt", 3), ("base_sha", "d" * 40),
])

def test_bridge_rejects_source_run_mismatch(field, value):
    evidence = _evidence()
    evidence["source"][field] = value
    with pytest.raises(RecoveryEvidenceBridgeError):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40,
        )


def test_bridge_accepts_exact_three_worker_workflow_provenance():
    evidence = _evidence()
    evidence["source"]["workflow"] = ".github/workflows/orca-three-worker-goal-runtime.yml"
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "REVIEW_REQUIRED"




def test_bridge_accepts_exact_one_worker_canary_workflow_provenance():
    evidence = _evidence()
    evidence["source"]["workflow"] = ".github/workflows/orca-one-worker-canary.yml"
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "REVIEW_REQUIRED"


def test_bridge_rejects_failed_receipt_without_conservative_hold():
    evidence = _evidence()
    evidence["results"][0]["recovery_ai_hold"]["retry_authorized"] = True
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_failure_hold_invalid"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40,
        )


def test_bridge_reports_no_failure_for_completed_receipt():
    evidence = _evidence()
    evidence["results"][0]["status"] = "completed"
    evidence["results"][0].pop("recovery_ai_hold")
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "NO_FAILURE_RECEIPTS"
    assert result["failed_receipts"] == []



def _authoritative_queue(evidence):
    return {
        "schema_version": 1, "revision": evidence["queue"]["revision"],
        "global_hold": False, "emergency_stop": False,
        "tasks": [], "leases": {},
        "results": copy.deepcopy(evidence["results"]),
    }


def test_bridge_matches_receipt_to_exact_authoritative_queue_snapshot():
    evidence = _evidence()
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
        queue_state=_authoritative_queue(evidence),
    )
    assert result["status"] == "REVIEW_REQUIRED"


def test_bridge_rejects_queue_snapshot_with_missing_receipt():
    evidence = _evidence()
    queue_state = _authoritative_queue(evidence)
    queue_state["results"] = []
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_receipt_not_in_authoritative_queue"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40, queue_state=queue_state,
        )


def test_bridge_rejects_queue_snapshot_revision_mismatch():
    evidence = _evidence()
    queue_state = _authoritative_queue(evidence)
    queue_state["revision"] += 1
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_queue_revision_mismatch"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40, queue_state=queue_state,
        )


def _current_run_receipt(task_id):
    return {
        "task_id": task_id,
        "lease_id": ("d" * 64),
        "status": "failed",
        "source_run_id": "700001",
        "source_run_attempt": 2,
        "base_sha": "a" * 40,
    }


def test_receipt_evidence_requires_exact_three_expected_current_run_receipts():
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    expected = ["task-a", "task-b", "task-c"]
    evidence = build_receipt_evidence(
        repository="nonkun12/line-bot",
        run_id="700001",
        run_attempt=2,
        base_sha="a" * 40,
        queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json",
        queue_ref_sha="c" * 40,
        queue_revision=19,
        receipts=[_current_run_receipt(task_id) for task_id in expected],
        expected_task_ids=expected,
    )
    assert {row["task_id"] for row in evidence["results"]} == set(expected)


def test_receipt_evidence_rejects_missing_current_run_worker_receipt():
    from scripts.orca_multi_lease_goal_runtime_adapter import (
        MultiLeaseAdapterError,
        build_receipt_evidence,
    )

    with pytest.raises(MultiLeaseAdapterError, match="multi_lease_current_run_receipts_incomplete"):
        build_receipt_evidence(
            repository="nonkun12/line-bot",
            run_id="700001",
            run_attempt=2,
            base_sha="a" * 40,
            queue_branch="orca-state",
            queue_path="state/multi-lease-queue.json",
            queue_ref_sha="c" * 40,
            queue_revision=19,
            receipts=[_current_run_receipt("task-a"), _current_run_receipt("task-b")],
            expected_task_ids=["task-a", "task-b", "task-c"],
        )
