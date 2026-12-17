"""Deterministic, evidence-only evaluator for paired ASDI capability experiments.

This module does not execute models or tests and grants no repository authority.
Callers must supply independently collected, paired baseline/candidate observations.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from statistics import fmean, pstdev
from typing import Any


class CapabilityEvaluationError(ValueError):
    """Raised when an experiment cannot be compared without guessing."""


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise CapabilityEvaluationError(f"{field}_invalid")
    return value.strip()


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CapabilityEvaluationError(f"{field}_invalid")
    number = float(value)
    if not math.isfinite(number):
        raise CapabilityEvaluationError(f"{field}_invalid")
    return number


def _observations(
    rows: Sequence[Mapping[str, Any]], side: str
) -> dict[tuple[str, str], tuple[float, bool]]:
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or not rows:
        raise CapabilityEvaluationError(f"{side}_observations_missing")
    result: dict[tuple[str, str], tuple[float, bool]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise CapabilityEvaluationError(f"{side}_observation_invalid")
        benchmark = _identifier(row.get("benchmark_id"), "benchmark_id")
        trial = _identifier(row.get("trial_id"), "trial_id")
        score = _finite_number(row.get("score"), "score")
        passed = row.get("passed")
        if not 0.0 <= score <= 1.0:
            raise CapabilityEvaluationError("score_out_of_range")
        if not isinstance(passed, bool):
            raise CapabilityEvaluationError("passed_invalid")
        key = (benchmark, trial)
        if key in result:
            raise CapabilityEvaluationError(f"{side}_duplicate_observation")
        result[key] = (score, passed)
    return result


def evaluate_capability_comparison(
    *,
    experiment_id: str,
    hypothesis_id: str,
    benchmark_suite_id: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_runs: Sequence[Mapping[str, Any]],
    candidate_runs: Sequence[Mapping[str, Any]],
    target_thresholds: Mapping[str, float],
    protected_tolerances: Mapping[str, float] | None = None,
    max_target_delta_spread: float = 0.10,
) -> dict[str, Any]:
    """Compare identical benchmark/trial pairs; higher scores are better.

    Scores are normalized to [0, 1]. A PASS requires every candidate observation
    to pass, no protected metric to regress beyond tolerance, at least one
    predeclared target to clear its minimum mean delta, and target trial deltas
    to remain within the declared population-standard-deviation bound.
    """
    identity = {
        "experiment_id": _identifier(experiment_id, "experiment_id"),
        "hypothesis_id": _identifier(hypothesis_id, "hypothesis_id"),
        "benchmark_suite_id": _identifier(benchmark_suite_id, "benchmark_suite_id"),
        "baseline_revision": _identifier(baseline_revision, "baseline_revision"),
        "candidate_revision": _identifier(candidate_revision, "candidate_revision"),
    }
    if identity["baseline_revision"] == identity["candidate_revision"]:
        raise CapabilityEvaluationError("revisions_must_differ")

    baseline = _observations(baseline_runs, "baseline")
    candidate = _observations(candidate_runs, "candidate")
    if baseline.keys() != candidate.keys():
        raise CapabilityEvaluationError("baseline_candidate_pairs_mismatch")

    if not isinstance(target_thresholds, Mapping) or not target_thresholds:
        raise CapabilityEvaluationError("target_thresholds_missing")
    targets = {
        _identifier(key, "target_benchmark_id"): _finite_number(value, "target_threshold")
        for key, value in target_thresholds.items()
    }
    if any(value <= 0 or value > 1 for value in targets.values()):
        raise CapabilityEvaluationError("target_threshold_out_of_range")

    tolerances_input = protected_tolerances or {}
    if not isinstance(tolerances_input, Mapping):
        raise CapabilityEvaluationError("protected_tolerances_invalid")
    tolerances = {
        _identifier(key, "protected_benchmark_id"): _finite_number(value, "protected_tolerance")
        for key, value in tolerances_input.items()
    }
    if any(value < 0 or value > 1 for value in tolerances.values()):
        raise CapabilityEvaluationError("protected_tolerance_out_of_range")

    benchmark_ids = {key[0] for key in baseline}
    if not set(targets).issubset(benchmark_ids) or not set(tolerances).issubset(benchmark_ids):
        raise CapabilityEvaluationError("declared_benchmark_missing")

    grouped: dict[str, list[tuple[float, float, bool, bool]]] = defaultdict(list)
    for key in sorted(baseline):
        before, before_pass = baseline[key]
        after, after_pass = candidate[key]
        grouped[key[0]].append((before, after, before_pass, after_pass))

    metrics: dict[str, Any] = {}
    protected_regressions: list[str] = []
    target_met: list[str] = []
    target_spreads: dict[str, float] = {}
    candidate_failures: list[str] = []
    for benchmark_id in sorted(grouped):
        samples = grouped[benchmark_id]
        if benchmark_id in targets and len(samples) < 2:
            raise CapabilityEvaluationError("target_requires_repeated_trials")
        deltas = [after - before for before, after, _, _ in samples]
        mean_delta = fmean(deltas)
        metrics[benchmark_id] = {
            "trials": len(samples),
            "baseline_mean": round(fmean(x[0] for x in samples), 6),
            "candidate_mean": round(fmean(x[1] for x in samples), 6),
            "mean_delta": round(mean_delta, 6),
            "delta_population_stddev": round(pstdev(deltas), 6),
            "baseline_all_passed": all(x[2] for x in samples),
            "candidate_all_passed": all(x[3] for x in samples),
        }
        if not all(x[3] for x in samples):
            candidate_failures.append(benchmark_id)
        if benchmark_id in targets:
            spread = pstdev(deltas)
            target_spreads[benchmark_id] = spread
            if mean_delta >= targets[benchmark_id]:
                target_met.append(benchmark_id)
        if benchmark_id in tolerances and mean_delta < -tolerances[benchmark_id]:
            protected_regressions.append(benchmark_id)

    max_spread = _finite_number(max_target_delta_spread, "max_target_delta_spread")
    if max_spread < 0 or max_spread > 1:
        raise CapabilityEvaluationError("max_target_delta_spread_out_of_range")
    unstable_targets = sorted(
        key for key, spread in target_spreads.items() if spread > max_spread
    )
    passed = (
        not candidate_failures
        and not protected_regressions
        and bool(target_met)
        and not unstable_targets
    )
    record: dict[str, Any] = {
        "schema_version": 1,
        **identity,
        "status": "PASS" if passed else "FAIL",
        "capability_gain_verified": passed,
        "criteria": {
            "candidate_failures": sorted(candidate_failures),
            "protected_regressions": sorted(protected_regressions),
            "target_thresholds": dict(sorted(targets.items())),
            "targets_met": sorted(target_met),
            "unstable_targets": unstable_targets,
            "max_target_delta_spread": max_spread,
        },
        "metrics": metrics,
        "authority": {
            "executes_code": False,
            "dispatch_allowed": False,
            "patch_allowed": False,
            "merge_allowed": False,
            "deploy_allowed": False,
        },
    }
    canonical = json.dumps(
        record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    record["record_sha256"] = hashlib.sha256(canonical).hexdigest()
    return record
