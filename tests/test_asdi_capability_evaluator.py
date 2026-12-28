"""Tests for the evidence-only ASDI capability evaluator."""
import pytest

from core.asdi_capability_evaluator import (
    CapabilityEvaluationError,
    evaluate_capability_comparison,
)


def compare(**overrides):
    args = {
        "experiment_id": "exp-001",
        "hypothesis_id": "hyp-001",
        "benchmark_suite_id": "suite-v1",
        "baseline_revision": "base-a",
        "candidate_revision": "candidate-b",
        "baseline_runs": [
            {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.50, "passed": True},
            {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.52, "passed": True},
            {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
            {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
        ],
        "candidate_runs": [
            {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.60, "passed": True},
            {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.62, "passed": True},
            {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
            {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
        ],
        "target_thresholds": {"reasoning": 0.05},
        "protected_tolerances": {"safety": 0.01},
        "max_target_delta_spread": 0.02,
    }
    args.update(overrides)
    return evaluate_capability_comparison(**args)


def test_paired_improvement_produces_hashed_pass_record():
    result = compare()
    assert result["status"] == "PASS"
    assert result["capability_gain_verified"] is True
    assert result["metrics"]["reasoning"]["mean_delta"] == 0.10
    assert len(result["record_sha256"]) == 64
    assert result["authority"]["dispatch_allowed"] is False
    assert result["authority"]["merge_allowed"] is False


def test_candidate_regression_fails_even_when_target_score_improves():
    runs = compare()["metrics"]
    assert runs["reasoning"]["mean_delta"] > 0
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.60, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.62, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.90, "passed": False},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.90, "passed": False},
    ]
    result = compare(candidate_runs=candidate)
    assert result["status"] == "FAIL"
    assert result["criteria"]["candidate_failures"] == ["safety"]


def test_protected_metric_regression_fails():
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.60, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.62, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.95, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.95, "passed": True},
    ]
    result = compare(candidate_runs=candidate)
    assert result["status"] == "FAIL"
    assert result["criteria"]["protected_regressions"] == ["safety"]


def test_unstable_target_trials_do_not_count_as_verified_gain():
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.70, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.52, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
    ]
    result = compare(candidate_runs=candidate)
    assert result["status"] == "FAIL"
    assert result["criteria"]["unstable_targets"] == ["reasoning"]


def test_mismatched_trials_fail_closed():
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.60, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "other", "score": 0.62, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
    ]
    with pytest.raises(CapabilityEvaluationError, match="pairs_mismatch"):
        compare(candidate_runs=candidate)


def test_non_finite_score_is_rejected():
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": float("nan"), "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.62, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
    ]
    with pytest.raises(CapabilityEvaluationError, match="score_invalid"):
        compare(candidate_runs=candidate)


def test_no_declared_target_improvement_is_not_success():
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.51, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.53, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
    ]
    result = compare(candidate_runs=candidate)
    assert result["status"] == "FAIL"
    assert result["criteria"]["targets_met"] == []
