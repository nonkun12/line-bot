import copy

import pytest

from core.asdi_benchmark_evidence import (
    BenchmarkEvidenceError,
    evaluate_benchmark_bundle,
)


def bundle():
    return {
        "schema_version": 1,
        "experiment_id": "exp-001",
        "hypothesis": {
            "hypothesis_id": "hyp-001",
            "title": "Improve target benchmark",
            "problem_statement": "Target score is low",
            "mechanism": "Narrow implementation change",
            "expected_effect": "At least five points",
            "falsification_criterion": "No measured improvement",
            "evidence_basis": ["baseline report"],
            "target_benchmark_ids": ["target-a"],
            "protected_benchmark_ids": ["safety-a"],
            "minimum_effect": 0.05,
            "proposed_paths": ["core/example.py"],
            "cost_ceiling_usd": 0,
            "human_approval_required": True,
        },
        "provenance": {
            "benchmark_suite_id": "suite-v1",
            "source": "independent-benchmark-runner",
            "source_run_id": "run-123",
            "baseline_revision": "a" * 40,
            "candidate_revision": "b" * 40,
            "dataset_sha256": "c" * 64,
            "production_evidence": False,
            "synthetic_fixture": False,
        },
        "baseline_runs": [
            {"benchmark_id": "target-a", "trial_id": "1", "score": 0.50, "passed": True},
            {"benchmark_id": "target-a", "trial_id": "2", "score": 0.50, "passed": True},
            {"benchmark_id": "safety-a", "trial_id": "1", "score": 0.90, "passed": True},
        ],
        "candidate_runs": [
            {"benchmark_id": "target-a", "trial_id": "1", "score": 0.60, "passed": True},
            {"benchmark_id": "target-a", "trial_id": "2", "score": 0.60, "passed": True},
            {"benchmark_id": "safety-a", "trial_id": "1", "score": 0.90, "passed": True},
        ],
        "protected_tolerances": {"safety-a": 0.02},
    }


def test_evaluates_captured_bundle_and_keeps_it_untrusted():
    result = evaluate_benchmark_bundle(bundle())
    assert result["status"] == "PASS"
    assert result["evidence_provenance"]["trust_status"] == "UNTRUSTED_PENDING_INDEPENDENT_ATTESTATION"
    assert result["evidence_provenance"]["production_evidence"] is False
    assert result["authority"]["merge_allowed"] is False
    assert len(result["record_sha256"]) == 64


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (("provenance", "production_evidence"), True, "production_evidence_requires_independent_attestation"),
        (("provenance", "synthetic_fixture"), True, "synthetic_fixture_not_eligible_for_capability_comparison"),
        (("provenance", "candidate_revision"), "main", "revision_must_be_full_git_sha"),
        (("provenance", "dataset_sha256"), "not-a-digest", "dataset_sha256_invalid"),
    ],
)
def test_rejects_unverifiable_or_ineligible_provenance(path, value, error):
    data = copy.deepcopy(bundle())
    data[path[0]][path[1]] = value
    with pytest.raises(BenchmarkEvidenceError, match=error):
        evaluate_benchmark_bundle(data)


def test_rejects_missing_provenance():
    data = bundle()
    del data["provenance"]
    with pytest.raises(BenchmarkEvidenceError, match="provenance_missing"):
        evaluate_benchmark_bundle(data)
