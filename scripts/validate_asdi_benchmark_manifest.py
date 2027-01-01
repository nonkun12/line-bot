"""Validate the checked-in ASDI benchmark provenance manifest offline."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


REQUIRED_GATES = {
    "Obtain dataset access under its published conditions",
    "Pin an immutable upstream revision and record its commit identifier",
    "Verify license and terms for all upstream task content and referenced applications",
    "Compute and independently reproduce dataset and harness SHA-256 digests",
    "Establish a no-paid-API agent execution path or explicitly mark the suite non-free",
    "Run isolated feasibility tests without production credentials or external side effects",
    "Obtain an independent attestation bound to the exact evidence record digest",
}


def validate_manifest(data: Any) -> None:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("manifest_schema_invalid")
    if data.get("manifest_status") != "RESEARCH_ONLY_NOT_ADMITTED":
        raise ValueError("manifest_must_remain_research_only")
    if data.get("evidence_eligible") is not False:
        raise ValueError("manifest_must_not_be_evidence_eligible")
    datasets = data.get("datasets")
    if not isinstance(datasets, list) or not datasets:
        raise ValueError("datasets_invalid")
    for item in datasets:
        if not isinstance(item, dict):
            raise ValueError("dataset_entry_invalid")
        if item.get("admission_decision") != "DEFERRED":
            raise ValueError("dataset_admission_requires_separate_review")
        if item.get("redistribution_approved") is not False:
            raise ValueError("redistribution_must_not_be_assumed")
        if item.get("execution_approved") is not False:
            raise ValueError("execution_must_not_be_assumed")
        if item.get("source_revision") is None:
            if item.get("revision_status") != "UNPINNED_REQUIRES_ACCESS_AND_IMMUTABLE_REVISION":
                raise ValueError("unresolved_revision_must_be_explicit")
    gates = data.get("required_before_admission")
    if not isinstance(gates, list) or not REQUIRED_GATES.issubset(set(gates)):
        raise ValueError("admission_gates_incomplete")


def main() -> int:
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "asdi" / "provenance-manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    validate_manifest(data)
    print("ASDI_BENCHMARK_MANIFEST_VALID: RESEARCH_ONLY_NOT_ADMITTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
