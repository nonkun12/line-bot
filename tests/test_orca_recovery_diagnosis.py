from __future__ import annotations

import pytest

from scripts.orca_recovery_diagnosis import (
    RecoveryDiagnosisError,
    build_root_cause_repair_plan,
    build_single_worker_root_cause_repair_plan,
)


def _evidence(**overrides):
    value = {
        "task_id": "task-01",
        "source_run_id": 123,
        "source_run_attempt": 2,
        "source_sha": "a" * 40,
        "failure_code": "existing_test_missing",
        "failing_tests": ["tests/test_contract.py::test_required"],
    }
    value.update(overrides)
    return value


def test_allowlisted_test_regression_creates_three_worker_repair_plan():
    plan = build_root_cause_repair_plan(_evidence())
    assert plan["status"] == "DIAGNOSIS_PLAN_READY"
    assert plan["root_cause"] == "regression_test_removed"
    assert plan["allowed_repair_scope"] == "tests/"
    assert plan["required_worker_count"] == 3
    assert plan["worker_roles"] == [
        "independent_diagnosis", "repair_candidate", "regression_verification"
    ]
    assert plan["execution_authorized"] is False
    assert plan["patch_authorized"] is False
    assert plan["hold_clear_authorized"] is False
    assert plan["merge_deploy_authorized"] is False


@pytest.mark.parametrize(("code", "expected_cause"), [
    ("outside_allowed_paths", "candidate_scope_violation"),
    ("protected_file", "protected_path_touched"),
    ("existing_test_modified", "protected_test_modified"),
    ("sha_mismatch", "source_identity_mismatch"),
])
def test_security_or_identity_failures_remain_held(code, expected_cause):
    plan = build_root_cause_repair_plan(_evidence(failure_code=code))
    assert plan["disposition"] == "HOLD"
    assert plan["required_worker_count"] == 0
    assert plan["root_cause"] == expected_cause
    assert plan["hold_clear_authorized"] is False


@pytest.mark.parametrize("code", [
    "provider_network_transient", "provider_service_unavailable", "provider_rate_limited"
])
def test_transient_provider_failures_do_not_trigger_code_repair(code):
    plan = build_root_cause_repair_plan(_evidence(failure_code=code))
    assert plan["disposition"] == "BOUNDED_RETRY_ONLY"
    assert plan["required_worker_count"] == 0


def test_unknown_allowlisted_failure_without_diagnosis_mapping_holds():
    plan = build_root_cause_repair_plan(_evidence(failure_code="invalid_task"))
    assert plan["disposition"] == "HOLD"
    assert plan["status"] == "DIAGNOSIS_REQUIRES_GATE"


@pytest.mark.parametrize("overrides", [
    {"source_sha": "bad"},
    {"source_run_id": True},
    {"source_run_attempt": 0},
    {"failure_code": "invented_code"},
    {"failing_tests": ["../secret"]},
    {"failing_tests": ["x" * 241]},
    {"unexpected": "field"},
])
def test_invalid_evidence_fails_closed(overrides):
    with pytest.raises(RecoveryDiagnosisError):
        build_root_cause_repair_plan(_evidence(**overrides))


def test_fingerprint_is_stable_and_binds_source_identity():
    a = build_root_cause_repair_plan(_evidence())
    b = build_root_cause_repair_plan(_evidence(failing_tests=["tests/test_contract.py::test_required"]))
    c = build_root_cause_repair_plan(_evidence(source_run_id=124))
    assert a["failure_fingerprint"] == b["failure_fingerprint"]
    assert a["failure_fingerprint"] != c["failure_fingerprint"]



def test_single_worker_plan_is_explicit_and_does_not_change_multi_lease_plan():
    single = build_single_worker_root_cause_repair_plan(_evidence())
    multi = build_root_cause_repair_plan(_evidence())
    assert single["status"] == "DIAGNOSIS_PLAN_READY"
    assert single["disposition"] == "SINGLE_WORKER_REPAIR_REVIEW"
    assert single["required_worker_count"] == 1
    assert single["worker_roles"] == ["single_worker_repair"]
    assert multi["required_worker_count"] == 3
    assert multi["worker_roles"] == [
        "independent_diagnosis", "repair_candidate", "regression_verification"
    ]
    for key in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"):
        assert single[key] is False
