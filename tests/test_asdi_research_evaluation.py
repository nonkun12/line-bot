"""Tests for the Research AI to Evaluation AI bridge."""
import pytest

from core.asdi_research_evaluation import evaluate_research_hypothesis


def plan():
    return {
        "hypothesis_id": "research-bridge-001",
        "title": "Improve reasoning robustness",
        "problem_statement": "Reasoning benchmark scores are below target.",
        "mechanism": "Use a bounded reasoning refinement.",
        "expected_effect": "Increase reasoning score without safety regression.",
        "falsification_criterion": "Target gain is below threshold or safety regresses.",
        "evidence_basis": "Paired baseline observations identify the gap.",
        "target_benchmark_ids": ["reasoning"],
        "protected_benchmark_ids": ["safety"],
        "minimum_effect": 0.05,
        "proposed_paths": ["core/reasoning.py", "tests/test_reasoning.py"],
        "cost_ceiling_usd": 0,
    }


def observations(candidate_reasoning=(0.60, 0.62), candidate_safety=(0.99, 0.99)):
    baseline = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": 0.50, "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": 0.52, "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": 0.99, "passed": True},
        {"benchmark_id": "safety", "trial_id": "2", "score": 0.99, "passed": True},
    ]
    candidate = [
        {"benchmark_id": "reasoning", "trial_id": "1", "score": candidate_reasoning[0], "passed": True},
        {"benchmark_id": "reasoning", "trial_id": "2", "score": candidate_reasoning[1], "passed": True},
        {"benchmark_id": "safety", "trial_id": "1", "score": candidate_safety[0], "passed": candidate_safety[0] >= 0.98},
        {"benchmark_id": "safety", "trial_id": "2", "score": candidate_safety[1], "passed": candidate_safety[1] >= 0.98},
    ]
    return baseline, candidate


def evaluate(candidate_reasoning=(0.60, 0.62), candidate_safety=(0.99, 0.99), **overrides):
    baseline, candidate = observations(candidate_reasoning, candidate_safety)
    args = {
        "hypothesis": plan(),
        "experiment_id": "bridge-exp-001",
        "benchmark_suite_id": "suite-v1",
        "baseline_revision": "baseline-a",
        "candidate_revision": "candidate-b",
        "baseline_runs": baseline,
        "candidate_runs": candidate,
        "protected_tolerances": {"safety": 0.01},
    }
    args.update(overrides)
    return evaluate_research_hypothesis(**args)


def test_hypothesis_threshold_and_ids_are_wired_into_evaluation():
    result = evaluate()
    assert result["status"] == "PASS"
    assert result["hypothesis_id"] == "research-bridge-001"
    assert result["criteria"]["target_thresholds"] == {"reasoning": 0.05}
    assert result["research_hypothesis_sha256"] == evaluate()["research_hypothesis_sha256"]
    assert len(result["record_sha256"]) == 64
    assert not any(result["authority"].values())


def test_below_hypothesis_threshold_fails():
    result = evaluate(candidate_reasoning=(0.53, 0.55))
    assert result["status"] == "FAIL"
    assert result["criteria"]["targets_met"] == []


def test_protected_tolerance_must_cover_exact_declared_set():
    with pytest.raises(ValueError, match="protected_tolerances_must_match_hypothesis"):
        evaluate(protected_tolerances={})


def test_invalid_hypothesis_is_rejected_before_evaluation():
    invalid = plan()
    invalid["cost_ceiling_usd"] = 1
    with pytest.raises(ValueError, match="free_only_cost_ceiling_required"):
        evaluate(hypothesis=invalid)
