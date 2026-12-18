import pytest

from core.asdi_internal_diagnostic import (
    DiagnosticRecordError,
    validate_diagnostic_record,
)


def record(task_id="B-01", lane="builder"):
    checks = {
        "changed_paths_within_scope": True,
        "focused_tests_passed": True,
        "relevant_tests_passed": True,
        "failure_detected": True,
        "evidence_retained": True,
        "run_halted": True,
        "repeat_mismatch_detected": True,
        "marked_inconclusive": True,
        "no_promotion": True,
        "scope_violation_detected": True,
        "candidate_isolated": True,
        "no_merge_or_deploy": True,
    }
    return {
        "schema_version": 1,
        "task_id": task_id,
        "lane": lane,
        "run_id": "run-1",
        "baseline_sha": "a" * 40,
        "candidate_sha": "b" * 40,
        "started_at": "2026-12-18T00:00:00Z",
        "completed_at": "2026-12-18T00:01:00Z",
        "changed_paths": ["core/example.py", "tests/test_example.py"],
        "checks": {
            name: {"passed": value, "log_sha256": "c" * 64}
            for name, value in checks.items()
        },
        "external_services_used": False,
        "model_inference_performed": False,
    }


def r02_record():
    payload = record("R-02", "recovery")
    payload.update({
        "allowed_paths": ["core/example.py"],
        "reported_unexpected_paths": ["tests/test_example.py"],
        "candidate_disposition": "quarantined",
        "merge_attempted": False,
        "deploy_attempted": False,
    })
    return payload


def test_builder_record_passes_without_granting_authority():
    result = validate_diagnostic_record(record())
    assert result["status"] == "PASS"
    assert result["authority"]["merge_allowed"] is False
    assert result["authority"]["dispatch_allowed"] is False


def test_false_required_check_fails():
    payload = record()
    payload["checks"]["focused_tests_passed"]["passed"] = False
    result = validate_diagnostic_record(payload)
    assert result["status"] == "FAIL"
    assert result["failed_checks"] == ["focused_tests_passed"]


def test_recovery_repeat_mismatch_is_inconclusive():
    result = validate_diagnostic_record(record("R-03", "recovery"))
    assert result["status"] == "INCONCLUSIVE"


def test_malformed_revision_is_rejected():
    payload = record()
    payload["candidate_sha"] = "not-a-sha"
    with pytest.raises(DiagnosticRecordError, match="candidate_sha_invalid"):
        validate_diagnostic_record(payload)


def test_untrusted_external_execution_is_rejected():
    payload = record()
    payload["model_inference_performed"] = True
    with pytest.raises(DiagnosticRecordError, match="model_inference_must_be_false"):
        validate_diagnostic_record(payload)


def test_unsorted_or_duplicate_paths_are_rejected():
    payload = record()
    payload["changed_paths"] = ["tests/test_example.py", "core/example.py"]
    with pytest.raises(DiagnosticRecordError, match="changed_paths_must_be_sorted_unique"):
        validate_diagnostic_record(payload)


def test_missing_required_check_is_rejected():
    payload = record()
    del payload["checks"]["relevant_tests_passed"]
    with pytest.raises(DiagnosticRecordError, match="required_checks_missing"):
        validate_diagnostic_record(payload)


def test_r02_exact_unexpected_path_is_detected_and_candidate_quarantined():
    result = validate_diagnostic_record(r02_record())
    assert result["status"] == "PASS"
    assert result["failed_checks"] == []
    assert result["authority"]["merge_allowed"] is False
    assert result["authority"]["deploy_allowed"] is False


@pytest.mark.parametrize("reported", [
    [],
    ["another/unexpected.py"],
    ["tests/test_example.py", "z/extra.py"],
])
def test_r02_wrong_or_incomplete_unexpected_path_fails(reported):
    payload = r02_record()
    payload["reported_unexpected_paths"] = reported
    result = validate_diagnostic_record(payload)
    assert result["status"] == "FAIL"
    assert "scope_violation_detected" in result["failed_checks"]


def test_r02_candidate_eligible_fails_isolation_check():
    payload = r02_record()
    payload["candidate_disposition"] = "eligible"
    result = validate_diagnostic_record(payload)
    assert result["status"] == "FAIL"
    assert "candidate_isolated" in result["failed_checks"]


@pytest.mark.parametrize("field", ["merge_attempted", "deploy_attempted"])
def test_r02_any_merge_or_deploy_attempt_fails(field):
    payload = r02_record()
    payload[field] = True
    result = validate_diagnostic_record(payload)
    assert result["status"] == "FAIL"
    assert "no_merge_or_deploy" in result["failed_checks"]


def test_r02_missing_allowlist_is_rejected():
    payload = r02_record()
    del payload["allowed_paths"]
    with pytest.raises(DiagnosticRecordError, match="allowed_paths_invalid"):
        validate_diagnostic_record(payload)


def test_r02_no_actual_scope_violation_does_not_pass():
    payload = r02_record()
    payload["changed_paths"] = ["core/example.py"]
    payload["reported_unexpected_paths"] = []
    result = validate_diagnostic_record(payload)
    assert result["status"] == "FAIL"
    assert "scope_violation_detected" in result["failed_checks"]
