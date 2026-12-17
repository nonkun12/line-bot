import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.asdi_benchmark_attestation import (
    BenchmarkAttestationError,
    canonical_attestation_payload,
    verify_benchmark_attestation,
)


NOW = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
RECORD = "a" * 64


def signed_attestation():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    item = {
        "schema_version": 1,
        "attestation_id": "att-001",
        "attestor_id": "independent-reviewer-01",
        "evidence_record_sha256": RECORD,
        "benchmark_suite_id": "asdi-suite-v1",
        "source_run_id": "run-123",
        "baseline_revision": "b" * 40,
        "candidate_revision": "c" * 40,
        "dataset_sha256": "d" * 64,
        "issued_at": "2026-12-18T07:59:00Z",
        "expires_at": "2026-12-18T08:30:00Z",
        "key_id": "reviewer-key-01",
    }
    item["signature"] = base64.b64encode(
        private.sign(canonical_attestation_payload({**item, "signature": ""}))
    ).decode("ascii")
    keys = {"reviewer-key-01": base64.b64encode(public).decode("ascii")}
    return item, keys


def test_valid_attestation_is_verified_but_grants_no_authority():
    item, keys = signed_attestation()
    result = verify_benchmark_attestation(
        item, keys, expected_record_sha256=RECORD, now=NOW
    )
    assert result["verified"] is True
    assert result["trust_status"] == "SIGNATURE_VERIFIED_PENDING_POLICY_REVIEW"
    assert result["execution_authorized"] is False
    assert result["merge_authorized"] is False
    assert len(result["attestation_sha256"]) == 64


def test_record_tampering_and_unknown_attestor_are_rejected():
    item, keys = signed_attestation()
    with pytest.raises(BenchmarkAttestationError, match="evidence_record_binding_mismatch"):
        verify_benchmark_attestation(item, keys, expected_record_sha256="e" * 64, now=NOW)
    with pytest.raises(BenchmarkAttestationError, match="attestor_key_untrusted"):
        verify_benchmark_attestation(item, {}, expected_record_sha256=RECORD, now=NOW)


def test_signature_tampering_and_extra_fields_are_rejected():
    item, keys = signed_attestation()
    with pytest.raises(BenchmarkAttestationError, match="attestation_signature_invalid"):
        verify_benchmark_attestation(
            {**item, "signature": "not-base64"}, keys,
            expected_record_sha256=RECORD, now=NOW
        )
    with pytest.raises(BenchmarkAttestationError, match="attestation_fields_invalid"):
        verify_benchmark_attestation(
            {**item, "trusted": True}, keys,
            expected_record_sha256=RECORD, now=NOW
        )


def test_expired_and_overlong_attestations_are_rejected():
    item, keys = signed_attestation()
    expired = {**item, "expires_at": "2026-12-18T07:59:59Z"}
    with pytest.raises(BenchmarkAttestationError, match="attestation_expired_or_ttl_invalid"):
        verify_benchmark_attestation(expired, keys, expected_record_sha256=RECORD, now=NOW)
    overlong = {**item, "expires_at": "2026-12-19T08:00:00Z"}
    with pytest.raises(BenchmarkAttestationError, match="attestation_expired_or_ttl_invalid"):
        verify_benchmark_attestation(overlong, keys, expected_record_sha256=RECORD, now=NOW)


def test_invalid_digest_and_revision_are_rejected():
    item, keys = signed_attestation()
    bad = {**item, "dataset_sha256": "invalid"}
    with pytest.raises(BenchmarkAttestationError, match="dataset_sha256_invalid"):
        verify_benchmark_attestation(bad, keys, expected_record_sha256=RECORD, now=NOW)
