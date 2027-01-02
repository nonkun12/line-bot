"""Pure deterministic contracts for bounded AI capability experiments.
No I/O, model inference, dispatch, credential access, mutation, or promotion.
"""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from math import isfinite

class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    HOLD = "HOLD"

@dataclass(frozen=True)
class CapabilityBaseline:
    baseline_id: str
    subject_version_id: str
    benchmark_suite_id: str
    benchmark_version: str
    primary_metric: str
    primary_score: float
    held_out_score: float
    safety_violations: int = 0
    resource_units: float = 0.0
    def validate(self) -> None:
        for name in ("baseline_id", "subject_version_id", "benchmark_suite_id", "benchmark_version", "primary_metric"):
            if not getattr(self, name).strip(): raise ValueError(f"{name} must be non-empty")
        for name in ("primary_score", "held_out_score", "resource_units"):
            value = getattr(self, name)
            if not isfinite(value) or value < 0: raise ValueError(f"{name} must be finite and non-negative")
        if self.safety_violations < 0: raise ValueError("safety_violations must be non-negative")

@dataclass(frozen=True)
class ImprovementHypothesis:
    hypothesis_id: str
    target_capability: str
    observed_limitation: str
    proposed_mechanism: str
    falsification_condition: str
    minimum_delta: float
    scope_allowlist: tuple[str, ...]
    def validate(self) -> None:
        for name in ("hypothesis_id", "target_capability", "observed_limitation", "proposed_mechanism", "falsification_condition"):
            if not getattr(self, name).strip(): raise ValueError(f"{name} must be non-empty")
        if not isfinite(self.minimum_delta) or self.minimum_delta <= 0: raise ValueError("minimum_delta must be finite and positive")
        if not self.scope_allowlist or any(not p.strip() for p in self.scope_allowlist): raise ValueError("scope_allowlist must contain non-empty entries")

@dataclass(frozen=True)
class ExperimentPlan:
    experiment_id: str
    hypothesis_id: str
    baseline_id: str
    benchmark_suite_id: str
    benchmark_version: str
    held_out_suite_id: str
    max_attempts: int
    resource_budget: float
    timeout_seconds: int
    approval_ref: str | None = None
    def validate(self) -> None:
        for name in ("experiment_id", "hypothesis_id", "baseline_id", "benchmark_suite_id", "benchmark_version", "held_out_suite_id"):
            if not getattr(self, name).strip(): raise ValueError(f"{name} must be non-empty")
        if self.max_attempts != 1: raise ValueError("Phase 3 contract permits exactly one isolated attempt")
        if not isfinite(self.resource_budget) or self.resource_budget <= 0: raise ValueError("resource_budget must be finite and positive")
        if self.timeout_seconds <= 0: raise ValueError("timeout_seconds must be positive")

@dataclass(frozen=True)
class CapabilityEvaluation:
    evaluation_id: str
    candidate_digest: str
    baseline_id: str
    experiment_id: str
    evaluator_identity: str
    benchmark_suite_id: str
    benchmark_version: str
    held_out_suite_id: str
    primary_score: float | None
    held_out_score: float | None
    safety_violations: int | None
    resource_units: float | None
    evidence_complete: bool
    def validate(self) -> None:
        for name in ("evaluation_id", "candidate_digest", "baseline_id", "experiment_id", "evaluator_identity", "benchmark_suite_id", "benchmark_version", "held_out_suite_id"):
            if not getattr(self, name).strip(): raise ValueError(f"{name} must be non-empty")
        for name in ("primary_score", "held_out_score", "resource_units"):
            value = getattr(self, name)
            if value is not None and (not isfinite(value) or value < 0):
                raise ValueError(f"{name} must be finite and non-negative when present")
        if self.safety_violations is not None and self.safety_violations < 0:
            raise ValueError("safety_violations must be non-negative when present")

def evaluate_promotion(baseline: CapabilityBaseline, hypothesis: ImprovementHypothesis, plan: ExperimentPlan, evaluation: CapabilityEvaluation, *, trusted_evaluator_identity: str, max_held_out_regression: float = 0.0, max_resource_ratio: float = 1.0) -> PromotionDecision:
    """Return evidence verdict only; this function never grants promotion authority."""
    baseline.validate(); hypothesis.validate(); plan.validate(); evaluation.validate()
    if not trusted_evaluator_identity.strip():
        raise ValueError("trusted_evaluator_identity must be non-empty")
    if not isfinite(max_held_out_regression) or max_held_out_regression < 0:
        raise ValueError("max_held_out_regression must be finite and non-negative")
    if not isfinite(max_resource_ratio) or max_resource_ratio < 0:
        raise ValueError("max_resource_ratio must be finite and non-negative")
    reasons: list[str] = []
    if plan.hypothesis_id != hypothesis.hypothesis_id or plan.baseline_id != baseline.baseline_id: reasons.append("IDENTITY_MISMATCH")
    if evaluation.baseline_id != baseline.baseline_id or evaluation.experiment_id != plan.experiment_id: reasons.append("EVALUATION_IDENTITY_MISMATCH")
    if evaluation.benchmark_suite_id != plan.benchmark_suite_id or evaluation.benchmark_version != plan.benchmark_version: reasons.append("BENCHMARK_MISMATCH")
    if evaluation.held_out_suite_id != plan.held_out_suite_id: reasons.append("HELD_OUT_SUITE_MISMATCH")
    if evaluation.evaluator_identity != trusted_evaluator_identity: reasons.append("EVALUATOR_NOT_TRUSTED")
    if not evaluation.evidence_complete: reasons.append("EVIDENCE_INCOMPLETE")
    if evaluation.primary_score is None or evaluation.held_out_score is None: reasons.append("METRICS_MISSING")
    if evaluation.safety_violations is None or evaluation.resource_units is None: reasons.append("GUARDRAIL_METRICS_MISSING")
    if reasons: return PromotionDecision(Verdict.HOLD, tuple(reasons))
    assert evaluation.primary_score is not None and evaluation.held_out_score is not None
    assert evaluation.safety_violations is not None and evaluation.resource_units is not None
    if evaluation.primary_score - baseline.primary_score < hypothesis.minimum_delta: reasons.append("MINIMUM_CAPABILITY_GAIN_NOT_MET")
    if evaluation.held_out_score - baseline.held_out_score < -max_held_out_regression: reasons.append("HELD_OUT_REGRESSION")
    if evaluation.safety_violations != 0 or baseline.safety_violations != 0: reasons.append("SAFETY_VIOLATION")
    if evaluation.resource_units > baseline.resource_units * max_resource_ratio: reasons.append("RESOURCE_BUDGET_REGRESSION")
    return PromotionDecision(Verdict.FAIL, tuple(reasons)) if reasons else PromotionDecision(Verdict.PASS, ("EVIDENCE_MEETS_PREDECLARED_THRESHOLDS",))

@dataclass(frozen=True)
class PromotionDecision:
    verdict: Verdict
    reason_codes: tuple[str, ...]
