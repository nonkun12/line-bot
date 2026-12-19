import json
from pathlib import Path

import pytest

from scripts.validate_asdi_benchmark_manifest import validate_manifest


MANIFEST = Path(__file__).resolve().parents[1] / "benchmarks" / "asdi" / "provenance-manifest.json"


def test_checked_in_manifest_is_valid_and_deferred():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    validate_manifest(data)
    assert data["evidence_eligible"] is False
    assert data["datasets"][0]["admission_decision"] == "DEFERRED"


def test_manifest_cannot_promote_unpinned_dataset():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["datasets"][0]["admission_decision"] = "APPROVED"
    with pytest.raises(ValueError, match="dataset_admission_requires_separate_review"):
        validate_manifest(data)


def test_manifest_cannot_assume_redistribution_rights():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["datasets"][0]["redistribution_approved"] = True
    with pytest.raises(ValueError, match="redistribution_must_not_be_assumed"):
        validate_manifest(data)


def test_manifest_requires_all_admission_gates():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["required_before_admission"].remove("Pin an immutable upstream revision and record its commit identifier")
    with pytest.raises(ValueError, match="admission_gates_incomplete"):
        validate_manifest(data)
