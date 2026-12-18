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
