"""Strict intake and evaluation for externally collected ASDI benchmark evidence.

This module never executes candidate code or a model. It validates a captured
benchmark bundle, evaluates paired observations, and labels evidence as
untrusted until an independent attestation workflow is added.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from core.asdi_research_evaluation import evaluate_research_hypothesis


class BenchmarkEvidenceError(ValueError):
    """Raised when a benchmark evidence bundle is incomplete or unsafe."""


_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _text(value: object, field: str, limit: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise BenchmarkEvidenceError(f"{field}_invalid")
    return value.strip()


def evaluate_benchmark_bundle(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a captured bundle; never promote it to trusted production evidence."""
    if not isinstance(bundle, Mapping):
        raise BenchmarkEvidenceError("bundle_invalid")
    if bundle.get("schema_version") != 1:
        raise BenchmarkEvidenceError("schema_version_unsupported")

    provenance = bundle.get("provenance")
    if not isinstance(provenance, Mapping):
        raise BenchmarkEvidenceError("provenance_missing")
    suite = _text(provenance.get("benchmark_suite_id"), "benchmark_suite_id")
    source = _text(provenance.get("source"), "source")
    source_run_id = _text(provenance.get("source_run_id"), "source_run_id")
    baseline_revision = _text(provenance.get("baseline_revision"), "baseline_revision")
    candidate_revision = _text(provenance.get("candidate_revision"), "candidate_revision")
    dataset_sha256 = _text(provenance.get("dataset_sha256"), "dataset_sha256", 64)
    if not _SHA.fullmatch(baseline_revision) or not _SHA.fullmatch(candidate_revision):
        raise BenchmarkEvidenceError("revision_must_be_full_git_sha")
    if baseline_revision == candidate_revision:
        raise BenchmarkEvidenceError("revisions_must_differ")
    if not _DIGEST.fullmatch(dataset_sha256):
        raise BenchmarkEvidenceError("dataset_sha256_invalid")
    if provenance.get("production_evidence") is not False:
        raise BenchmarkEvidenceError("production_evidence_requires_independent_attestation")
    if provenance.get("synthetic_fixture") is not False:
        raise BenchmarkEvidenceError("synthetic_fixture_not_eligible_for_capability_comparison")

    result = evaluate_research_hypothesis(
        hypothesis=bundle.get("hypothesis"),
        experiment_id=_text(bundle.get("experiment_id"), "experiment_id"),
        benchmark_suite_id=suite,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_runs=bundle.get("baseline_runs"),
        candidate_runs=bundle.get("candidate_runs"),
        protected_tolerances=bundle.get("protected_tolerances"),
        max_target_delta_spread=bundle.get("max_target_delta_spread", 0.10),
    )
    result["evidence_provenance"] = {
        "source": source,
        "source_run_id": source_run_id,
        "dataset_sha256": dataset_sha256,
        "production_evidence": False,
        "synthetic_fixture": False,
        "trust_status": "UNTRUSTED_PENDING_INDEPENDENT_ATTESTATION",
        "execution_performed_by_this_tool": False,
    }
    canonical = json.dumps(
        {k: v for k, v in result.items() if k != "record_sha256"},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    result["record_sha256"] = hashlib.sha256(canonical).hexdigest()
    return result
