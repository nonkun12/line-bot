from __future__ import annotations

from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence
from scripts.orca_recovery_evidence_bridge import build_recovery_hold


RUN_ID = "12345"
RUN_ATTEMPT = 2
SOURCE_SHA = "a" * 40
QUEUE_SHA = "b" * 40
EVIDENCE_SHA = "c" * 64
TASK_ID = "task-001"


def _evidence(failure_code: str = "existing_test_missing") -> dict:
    outcome = {
        "status": "FAILED",
        "lease_id": "lease-001",
        "failure_reason_code": failure_code,
        "worker_diagnostic": {
            "failure_code": failure_code,
            "failing_tests": ["tests/test_example.py::test_contract"],
            "stderr": "must never be forwarded",
        },
    }
    receipt = {
        "source_run_id": RUN_ID,
        "source_run_attempt": RUN_ATTEMPT,
        "base_sha": SOURCE_SHA,
        "task_id": TASK_ID,
        "lease_id": "lease-001",
        "status": "failed",
        "evidence_sha256": EVIDENCE_SHA,
        "recovery_ai_hold": {
            "decision": "HOLD",
            "fingerprint": EVIDENCE_SHA,
            "requires_human": True,
            "retry_authorized": False,
            "resume_authorized": False,
            "hold_clear_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    return build_receipt_evidence(
        repository="nonkun12/line-bot",
        run_id=RUN_ID,
        run_attempt=RUN_ATTEMPT,
        base_sha=SOURCE_SHA,
        queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json",
        queue_ref_sha=QUEUE_SHA,
        queue_revision=7,
        receipts=[receipt],
        expected_task_ids=[TASK_ID],
        worker_outcomes={TASK_ID: outcome},
    )


def test_failure_diagnosis_is_bound_and_reaches_recovery_hold() -> None:
    evidence = _evidence()
    worker = evidence["worker_outcomes"][TASK_ID]
    diagnosis = worker["recovery_diagnosis"]

    assert diagnosis["status"] == "DIAGNOSIS_PLAN_READY"
    assert diagnosis["task_id"] == TASK_ID
    assert diagnosis["source_run_id"] == int(RUN_ID)
    assert diagnosis["source_run_attempt"] == RUN_ATTEMPT
    assert diagnosis["source_sha"] == SOURCE_SHA
    assert diagnosis["required_worker_count"] == 3
    assert diagnosis["worker_roles"] == [
        "independent_diagnosis",
        "repair_candidate",
        "regression_verification",
    ]
    assert diagnosis["execution_authorized"] is False
    assert diagnosis["patch_authorized"] is False
    assert diagnosis["hold_clear_authorized"] is False
    assert diagnosis["merge_deploy_authorized"] is False
    assert "must never be forwarded" not in str(evidence)

    hold = build_recovery_hold(
        evidence,
        repository="nonkun12/line-bot",
        run_id=RUN_ID,
        run_attempt=RUN_ATTEMPT,
        source_sha=SOURCE_SHA,
    )
    failed = hold["failed_receipts"][0]
    assert failed["diagnosis_status"] == "DIAGNOSIS_PLAN_READY"
    assert failed["recovery_diagnosis"] == diagnosis
    assert hold["status"] == "REVIEW_REQUIRED"
    assert hold["retry_authorized"] is False
    assert hold["execution_authorized"] is False
    assert hold["patch_authorized"] is False
    assert hold["merge_deploy_authorized"] is False


def test_unknown_failure_code_is_preserved_as_non_authorizing_gate() -> None:
    evidence = _evidence("unknown_untrusted_failure")
    diagnosis = evidence["worker_outcomes"][TASK_ID]["recovery_diagnosis"]

    assert diagnosis["status"] == "DIAGNOSIS_REQUIRES_GATE"
    assert diagnosis["reason_code"] == "worker_failure_code_not_allowlisted"
    assert diagnosis["task_id"] == TASK_ID
    assert diagnosis["source_run_id"] == int(RUN_ID)
    assert diagnosis["source_run_attempt"] == RUN_ATTEMPT
    assert diagnosis["source_sha"] == SOURCE_SHA
    assert diagnosis["execution_authorized"] is False

    hold = build_recovery_hold(
        evidence,
        repository="nonkun12/line-bot",
        run_id=RUN_ID,
        run_attempt=RUN_ATTEMPT,
        source_sha=SOURCE_SHA,
    )
    assert hold["failed_receipts"][0]["diagnosis_status"] == "DIAGNOSIS_REQUIRES_GATE"
    assert hold["failed_receipts"][0]["recovery_diagnosis"]["reason_code"] == (
        "worker_failure_code_not_allowlisted"
    )
