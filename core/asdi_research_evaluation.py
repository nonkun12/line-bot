"""Fail-closed bridge from Research AI hypotheses to capability evaluation.

The bridge maps declared target benchmarks and minimum effect into the
evaluator, and requires explicit tolerances for every protected benchmark.
It consumes supplied observations only; it does not run benchmarks or grant
execution, patch, dispatch, merge, or deployment authority.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from core.asdi_capability_evaluator import evaluate_capability_comparison
from core.asdi_research_hypothesis import validate_research_hypothesis


def evaluate_research_hypothesis(
    *,
    hypothesis: Mapping[str, Any],
    experiment_id: str,
    benchmark_suite_id: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_runs: Sequence[Mapping[str, Any]],
    candidate_runs: Sequence[Mapping[str, Any]],
    protected_tolerances: Mapping[str, float],
    max_target_delta_spread: float = 0.10,
) -> dict[str, Any]:
    """Evaluate supplied paired observations against a validated research plan."""
    if not isinstance(protected_tolerances, Mapping):
        raise ValueError("protected_tolerances_invalid")

    plan = validate_research_hypothesis(dict(hypothesis))
    declared_protected = set(plan["protected_benchmark_ids"])
    supplied_protected = set(protected_tolerances)
    if supplied_protected != declared_protected:
        raise ValueError("protected_tolerances_must_match_hypothesis")

    result = evaluate_capability_comparison(
        experiment_id=experiment_id,
        hypothesis_id=plan["hypothesis_id"],
        benchmark_suite_id=benchmark_suite_id,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_runs=baseline_runs,
        candidate_runs=candidate_runs,
        target_thresholds={
            benchmark_id: plan["minimum_effect"]
            for benchmark_id in plan["target_benchmark_ids"]
        },
        protected_tolerances=protected_tolerances,
        max_target_delta_spread=max_target_delta_spread,
    )
    result["research_hypothesis_sha256"] = plan["sha256"]
    canonical = json.dumps(
        {key: value for key, value in result.items() if key != "record_sha256"},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    result["record_sha256"] = hashlib.sha256(canonical).hexdigest()
    return result
