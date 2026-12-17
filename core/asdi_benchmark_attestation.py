"""Verify independent Ed25519 attestations for immutable ASDI evidence records.

This module verifies a detached attestation only. Trust in an attestor comes
from the caller-supplied public-key registry, which must be provisioned out of
band by repository owners. It never executes benchmarks or promotes evidence
inside the capability evaluator.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class BenchmarkAttestationError(ValueError):
    """Raised when an attestation is malformed or cannot be trusted."""


_SIGNED_FIELDS = (
    "schema_version",
    "attestation_id",
    "attestor_id",
    "evidence_record_sha256",
    "benchmark_suite_id",
    "source_run_id",
    "baseline_revision",
    "candidate_revision",
    "dataset_sha256",
    "issued_at",
    "expires_at",
    "key_id",
)
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def canonical_attestation_payload(attestation: dict[str, Any]) -> bytes:
    """Return canonical signed bytes; reject extra or missing fields."""
    if (not isinstance(attestation, dict)
            or set(attestation) != set(_SIGNED_FIELDS) | {"signature"}):
        raise BenchmarkAttestationError("attestation_fields_invalid")
    return json.dumps(
        {key: attestation[key] for key in _SIGNED_FIELDS},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise BenchmarkAttestationError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise BenchmarkAttestationError(f"{field}_invalid") from None
    if parsed.tzinfo is None:
        raise BenchmarkAttestationError(f"{field}_timezone_missing")
    return parsed.astimezone(timezone.utc)


def verify_benchmark_attestation(
    attestation: dict[str, Any],
    trusted_public_keys: dict[str, str],
    *,
    expected_record_sha256: str,
    now: datetime | None = None,
    max_ttl_seconds: int = 86400,
) -> dict[str, Any]:
    """Verify signature, freshness, trusted key, and exact evidence-record binding.

    Public keys are base64-encoded raw 32-byte Ed25519 keys. The signature is
    base64-encoded over canonical_attestation_payload(attestation).
    """
    if not isinstance(trusted_public_keys, dict):
        raise BenchmarkAttestationError("trusted_public_keys_invalid")
    if not isinstance(expected_record_sha256, str) or not _DIGEST.fullmatch(expected_record_sha256):
        raise BenchmarkAttestationError("expected_record_digest_invalid")
    payload = canonical_attestation_payload(attestation)

    if type(attestation["schema_version"]) is not int or attestation["schema_version"] != 1:
        raise BenchmarkAttestationError("attestation_schema_invalid")
    for field in ("attestation_id", "attestor_id", "benchmark_suite_id", "source_run_id", "key_id"):
        value = attestation[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise BenchmarkAttestationError(f"{field}_invalid")
    for field in ("evidence_record_sha256", "dataset_sha256"):
        if not isinstance(attestation[field], str) or not _DIGEST.fullmatch(attestation[field]):
            raise BenchmarkAttestationError(f"{field}_invalid")
    for field in ("baseline_revision", "candidate_revision"):
        if not isinstance(attestation[field], str) or not _SHA.fullmatch(attestation[field]):
            raise BenchmarkAttestationError(f"{field}_invalid")
    if attestation["baseline_revision"] == attestation["candidate_revision"]:
        raise BenchmarkAttestationError("revisions_must_differ")
    if attestation["evidence_record_sha256"] != expected_record_sha256:
        raise BenchmarkAttestationError("evidence_record_binding_mismatch")

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise BenchmarkAttestationError("verification_clock_timezone_missing")
    current = current.astimezone(timezone.utc)
    issued = _parse_timestamp(attestation["issued_at"], "issued_at")
    expires = _parse_timestamp(attestation["expires_at"], "expires_at")
    ttl = (expires - issued).total_seconds()
    if issued > current or expires <= current or ttl <= 0 or ttl > max_ttl_seconds:
        raise BenchmarkAttestationError("attestation_expired_or_ttl_invalid")

    encoded_key = trusted_public_keys.get(attestation["key_id"])
    if not isinstance(encoded_key, str) or not encoded_key:
        raise BenchmarkAttestationError("attestor_key_untrusted")
    try:
        key_bytes = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(attestation["signature"], validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("invalid_ed25519_length")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, payload)
    except (ValueError, binascii.Error, InvalidSignature, TypeError):
        raise BenchmarkAttestationError("attestation_signature_invalid") from None

    return {
        "verified": True,
        "trust_status": "SIGNATURE_VERIFIED_PENDING_POLICY_REVIEW",
        "attestation_id": attestation["attestation_id"],
        "attestor_id": attestation["attestor_id"],
        "key_id": attestation["key_id"],
        "evidence_record_sha256": expected_record_sha256,
        "attestation_sha256": hashlib.sha256(payload).hexdigest(),
        "execution_authorized": False,
        "patch_authorized": False,
        "dispatch_authorized": False,
        "merge_authorized": False,
        "deploy_authorized": False,
    }
