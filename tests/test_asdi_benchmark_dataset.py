from __future__ import annotations

import copy

import pytest

from core.asdi_benchmark_dataset import (
    BenchmarkDatasetError,
    validate_dataset_manifest,
)


@pytest.fixture
def manifest():
    return {
        "schema_version": 1,
        "benchmark_suite_id": "public-agent-tasks-v1",
        "dataset_version": "1.0.0",
        "dataset_sha256": "a" * 64,
        "record_count": 120,
        "task_families": ["planning", "tool-use"],
        "source": {
            "name": "Example public benchmark",
            "url": "https://example.org/dataset",
            "license_id": "CC-BY-4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
        },
        "synthetic_fixture": False,
        "license_review_passed": True,
        "privacy_review_passed": True,
        "human_dataset_approval": True,
    }


def test_valid_manifest_remains_untrusted_and_ineligible(manifest):
    result = validate_dataset_manifest(manifest)
    assert result["trust_status"] == "UNTRUSTED_PENDING_INDEPENDENT_ATTESTATION"
    assert result["capability_evidence_eligible"] is False
    assert len(result["manifest_sha256"]) == 64


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("synthetic_fixture", True, "synthetic_dataset_rejected"),
        ("license_review_passed", False, "license_review_required"),
        ("privacy_review_passed", False, "privacy_review_required"),
        ("human_dataset_approval", False, "human_dataset_approval_required"),
        ("dataset_sha256", "not-a-digest", "dataset_sha256_invalid"),
        ("record_count", True, "record_count_invalid"),
        ("task_families", [], "task_families_invalid"),
    ],
)
def test_rejects_missing_or_unsafe_admission_conditions(manifest, field, value, error):
    candidate = copy.deepcopy(manifest)
    candidate[field] = value
    with pytest.raises(BenchmarkDatasetError, match=error):
        validate_dataset_manifest(candidate)


def test_rejects_non_https_source(manifest):
    manifest["source"]["url"] = "http://example.org/dataset"
    with pytest.raises(BenchmarkDatasetError, match="source_url_must_be_https"):
        validate_dataset_manifest(manifest)


def test_rejects_duplicate_task_families(manifest):
    manifest["task_families"] = ["planning", "planning"]
    with pytest.raises(BenchmarkDatasetError, match="task_families_invalid"):
        validate_dataset_manifest(manifest)


def test_manifest_hash_is_deterministic(manifest):
    first = validate_dataset_manifest(manifest)
    second = validate_dataset_manifest(copy.deepcopy(manifest))
    assert first["manifest_sha256"] == second["manifest_sha256"]
