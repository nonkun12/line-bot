from __future__ import annotations

import pytest

from scripts.orca_recovery_diagnosis import RecoveryDiagnosisError
from scripts.orca_recovery_failure_evidence import build_worker_failure_diagnosis


def _worker(**overrides):
    result = {
        "status": "FAILED",
        "failure_reason_code": "existing_test_missing",
        "failure_type": "RuntimeError",
        "worker_diagnostic": {
            "failure_code": "existing_test_missing",
            "failing_tests": ["tests/test_runtime.py::test_required_case"],
            "raw_stderr": "must never be forwarded",
        },
    }
    result.update(overrides)
    return result


def _build(worker=None):
    return build_worker_failure_diagnosis(
        worker_result=worker or _worker(),
        task_id="recovery-child-001",
        source_run_id=52942722405,
        source_run_attempt=1,
        source_sha="a" * 40,
    )


def test_allowlisted_failure_builds_three_role_non_authorizing_plan():
    plan = _build()
    assert plan["disposition"] == "THREE_WORKER_REPAIR_REVIEW"
    assert plan["required_worker_count"] == 3
    assert plan["worker_roles"] == [
        "independent_diagnosis", "repair_candidate", "regression_verification"
    ]
    assert plan["execution_authorized"] is False
    assert plan["patch_authorized"] is False
    assert plan["hold_clear_authorized"] is False
    assert plan["merge_deploy_authorized"] is False
    assert "raw_stderr" not in plan


def test_unrecognized_failure_is_rejected_closed():
    worker = _worker(failure_reason_code="unclassified")
    worker["worker_diagnostic"] = {"failure_code": "unclassified"}
    with pytest.raises(RecoveryDiagnosisError, match="not_allowlisted"):
        _build(worker)


def test_non_failed_worker_result_is_rejected():
    with pytest.raises(RecoveryDiagnosisError, match="worker_failure_result_required"):
        _build(_worker(status="REVIEW_PENDING"))


def test_unsafe_test_identifier_is_rejected():
    worker = _worker()
    worker["worker_diagnostic"]["failing_tests"] = ["../secrets.txt"]
    with pytest.raises(RecoveryDiagnosisError, match="failing_test_identifiers_invalid"):
        _build(worker)


def test_raw_exception_text_is_not_used_as_failure_code():
    worker = _worker(failure_reason_code="RuntimeError: arbitrary text")
    worker["worker_diagnostic"] = {"raw_stderr": "existing_test_missing"}
    with pytest.raises(RecoveryDiagnosisError, match="not_allowlisted"):
        _build(worker)
