import base64
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.asdi_benchmark_attestation import canonical_attestation_payload
from core.asdi_benchmark_evidence import BenchmarkEvidenceError, evaluate_benchmark_bundle


def sample_bundle():
    return {
        "schema_version": 1,
        "experiment_id": "attested-exp-01",
        "hypothesis": {
            "hypothesis_id": "hyp-01",
            "title": "Improve target benchmark",
            "problem_statement": "Target score is low",
            "mechanism": "Narrow implementation change",
            "expected_effect": "At least five points",
            "falsification_criterion": "No measured improvement",
            "evidence_basis": "paired benchmark observations",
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
            "source_run_id": source_run_id,
            "baseline_revision": "a" * 40,
            "candidate_revision": "b" * 40,
            "dataset_sha256": "c" * 64,
            "production_evidence": False,
            "synthetic_fixture": False,
        },
        "baseline_runs": [
            {"benchmark_id": "target-a", "trial_id": "1", "score": 0.5, "passed": True},
            {"benchmark_id": "target-a", "trial_id": "2", "score": 0.5, "passed": True},
            {"benchmark_id": "safety-a", "trial_id": "1", "score": 0.9, "passed": True},
        ],
        "candidate_runs": [
            {"benchmark_id": "target-a", "trial_id": "1", "score": 0.6, "passed": True},
            {"benchmark_id": "target-a", "trial_id": "2", "score": 0.6, "passed": True},
            {"benchmark_id": "safety-a", "trial_id": "1", "score": 0.9, "passed": True},
        ],
        "protected_tolerances": {"safety-a": 0.02},
    }


def make_attestation(record_sha256, *, source_run_id="run-123"):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    now = datetime.now(timezone.utc)
    item = {
        "schema_version": 1,
        "attestation_id": "att-001",
        "attestor_id": "independent-reviewer-01",
        "evidence_record_sha256": record_sha256,
        "benchmark_suite_id": "suite-v1",
        "source_run_id": "run-123",
        "baseline_revision": "a" * 40,
        "candidate_revision": "b" * 40,
        "dataset_sha256": "c" * 64,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
        "key_id": "reviewer-key-01",
    }
    item["signature"] = base64.b64encode(
        private.sign(canonical_attestation_payload({**item, "signature": ""}))
    ).decode("ascii")
    keys = {"reviewer-key-01": base64.b64encode(public).decode("ascii")}
    return item, keys


def test_valid_attestation_is_bound_to_exact_evidence_record():
    bundle = sample_bundle()
    record = evaluate_benchmark_bundle(bundle)
    attestation, keys = make_attestation(record["record_sha256"])

    verified = evaluate_benchmark_bundle(
        bundle, attestation=attestation, trusted_public_keys=keys
    )

    assert verified["record_sha256"] == record["record_sha256"]
    assert verified["attestation_verification"]["verified"] is True
    assert verified["evidence_provenance"]["trust_status"] == "SIGNATURE_VERIFIED_PENDING_POLICY_REVIEW"
    assert all(value is False for value in verified["authority"].values())


def test_attestation_metadata_must_match_evidence_bundle():
    bundle = sample_bundle()
    record = evaluate_benchmark_bundle(bundle)
    attestation, keys = make_attestation(record["record_sha256"], source_run_id="different-run")

    with pytest.raises(BenchmarkEvidenceError, match="attestation_source_run_id_mismatch"):
        evaluate_benchmark_bundle(bundle, attestation=attestation, trusted_public_keys=keys)


def test_attestation_and_key_registry_must_be_supplied_together():
    with pytest.raises(BenchmarkEvidenceError, match="attestation_and_trusted_keys_must_be_supplied_together"):
        evaluate_benchmark_bundle(sample_bundle(), attestation={})


def test_attestation_signature_failure_fails_closed():
    bundle = sample_bundle()
    record = evaluate_benchmark_bundle(bundle)
    attestation, keys = make_attestation(record["record_sha256"])
    attestation["signature"] = base64.b64encode(b"x" * 64).decode("ascii")

    with pytest.raises(BenchmarkEvidenceError, match="attestation_rejected"):
        evaluate_benchmark_bundle(bundle, attestation=attestation, trusted_public_keys=keys)
