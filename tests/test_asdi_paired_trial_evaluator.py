import pytest

from core.asdi_internal_diagnostic import DiagnosticRecordError
from core.asdi_paired_trial_evaluator import evaluate_paired_trials


def record(task_id="B-01", lane="builder", run_id="run-1"):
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
        "run_id": run_id,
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


def pair(task_id="B-01", lane="builder"):
    return [record(task_id, lane, "run-1"), record(task_id, lane, "run-2")]


def test_two_identical_trials_are_repeatable_and_authority_stays_disabled():
    result = evaluate_paired_trials(pair(), ["B-01"])
    assert result["tasks"]["B-01"]["status"] == "PASS"
    assert result["tasks"]["B-01"]["repeatability"] == "REPEATABLE"
    assert result["lanes"]["builder"]["pass_count"] == 1
    assert all(value is False for value in result["authority"].values())


def test_trial_outcome_mismatch_is_not_averaged_away():
    trials = pair()
    trials[1]["checks"]["focused_tests_passed"]["passed"] = False
    result = evaluate_paired_trials(trials, ["B-01"])
    assert result["tasks"]["B-01"]["status"] == "NON_DETERMINISTIC"
    assert result["tasks"]["B-01"]["repeatability"] == "MISMATCH"


def test_same_failed_result_remains_fail():
    trials = pair()
    for trial in trials:
        trial["checks"]["focused_tests_passed"]["passed"] = False
    result = evaluate_paired_trials(trials, ["B-01"])
    assert result["tasks"]["B-01"]["status"] == "FAIL"


def test_missing_trial_is_rejected():
    with pytest.raises(DiagnosticRecordError, match="trial_count_invalid"):
        evaluate_paired_trials(pair()[:1], ["B-01"])


def test_duplicate_run_id_is_rejected():
    trials = pair()
    trials[1]["run_id"] = trials[0]["run_id"]
    with pytest.raises(DiagnosticRecordError, match="duplicate_run_id"):
        evaluate_paired_trials(trials, ["B-01"])


def test_revision_mismatch_is_rejected():
    trials = pair()
    trials[1]["candidate_sha"] = "d" * 40
    result = None
    with pytest.raises(DiagnosticRecordError, match="paired_revision_mismatch"):
        evaluate_paired_trials(trials, ["B-01"])


def test_r03_never_becomes_pass():
    result = evaluate_paired_trials(pair("R-03", "recovery"), ["R-03"])
    assert result["tasks"]["R-03"]["status"] == "INCONCLUSIVE"
    assert result["lanes"]["recovery"]["pass_count"] == 0


def test_unexpected_task_is_rejected():
    trials = pair("B-02")
    for trial in trials:
        trial["checks"]["contract_preserved"] = {
            "passed": True, "log_sha256": "c" * 64
        }
        trial["checks"]["regression_tests_passed"] = {
            "passed": True, "log_sha256": "c" * 64
        }
    with pytest.raises(DiagnosticRecordError, match="task_coverage_mismatch"):
        evaluate_paired_trials(trials, ["B-01"])
