"""Versioned Ed25519 attestations for Recovery AI (verification only).

This module deliberately does not dispatch retries or consume approvals. Durable
one-time CAS consumption and workflow integration are separate mandatory gates.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class RecoveryAttestationError(ValueError):
    """A signed receipt or retry approval is malformed or untrusted."""


_RECEIPT_FIELDS = (
    "schema_version", "repository", "workflow", "source_run_id",
    "source_run_attempt", "task_id", "lease_id", "base_sha",
    "instruction_sha256", "allowed_paths", "result_status",
    "evidence_sha256", "issued_at", "expires_at", "key_id", "nonce",
    "reason_code",
)
_RETRY_FIELDS = (
    "schema_version", "approval_id", "action", "repository", "workflow",
    "source_run_id", "source_run_attempt", "task_id", "failed_receipt_sha256",
    "proposed_retry_attempt", "base_sha", "allowed_paths", "issued_at",
    "expires_at", "key_id", "nonce",
)
_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA64 = re.compile(r"[0-9a-f]{64}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{2,79}")
_ALLOWED_STATUSES = {"completed", "failed", "expired"}
_ALLOWED_REASON_CODES = {"worker_failure_receipt", "worker_lease_expired"}


def _canonical(envelope: dict[str, Any], fields: tuple[str, ...]) -> bytes:
    if not isinstance(envelope, dict) or set(envelope) != set(fields) | {"signature"}:
        raise RecoveryAttestationError("attestation_fields_invalid")
    return json.dumps(
        {key: envelope[key] for key in fields},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def _time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise RecoveryAttestationError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RecoveryAttestationError(f"{field}_invalid") from None
    if parsed.tzinfo is None:
        raise RecoveryAttestationError(f"{field}_timezone_missing")
    return parsed.astimezone(timezone.utc)


def _verify_signature(
    envelope: dict[str, Any], fields: tuple[str, ...],
    public_keys: Mapping[str, str], *, now: datetime | None,
    max_ttl_seconds: int,
) -> None:
    payload = _canonical(envelope, fields)
    key_id = envelope.get("key_id")
    if not isinstance(key_id, str) or not key_id.strip():
        raise RecoveryAttestationError("attestation_key_id_invalid")
    encoded_key = public_keys.get(key_id)
    if not isinstance(encoded_key, str) or not encoded_key:
        raise RecoveryAttestationError("attestation_key_untrusted")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise RecoveryAttestationError("verification_clock_timezone_missing")
    current = current.astimezone(timezone.utc)
    issued = _time(envelope.get("issued_at"), "issued_at")
    expires = _time(envelope.get("expires_at"), "expires_at")
    ttl = (expires - issued).total_seconds()
    if issued > current or expires <= current or ttl <= 0 or ttl > max_ttl_seconds:
        raise RecoveryAttestationError("attestation_expired_or_ttl_invalid")
    try:
        key_bytes = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(envelope.get("signature", ""), validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("invalid_ed25519_length")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, payload)
    except (ValueError, binascii.Error, InvalidSignature):
        raise RecoveryAttestationError("attestation_signature_invalid") from None


def _validate_paths(paths: Any) -> None:
    if not isinstance(paths, list) or not paths:
        raise RecoveryAttestationError("allowed_paths_invalid")
    if any(
        not isinstance(path, str) or not path.startswith("tests/")
        or ".." in path.split("/") or "*" in path or "\\" in path
        for path in paths
    ):
        raise RecoveryAttestationError("attestation_path_scope_invalid")
    if len(paths) != len(set(paths)):
        raise RecoveryAttestationError("allowed_paths_duplicate")


def verify_signed_worker_receipt(
    envelope: dict[str, Any], public_keys: Mapping[str, str], *,
    expected: Mapping[str, Any], now: datetime | None = None,
    max_ttl_seconds: int = 3600,
) -> bool:
    """Verify a worker receipt against caller-supplied authoritative identity."""
    if not isinstance(expected, Mapping) or not isinstance(public_keys, Mapping):
        raise RecoveryAttestationError("verification_input_invalid")
    _verify_signature(envelope, _RECEIPT_FIELDS, public_keys,
                      now=now, max_ttl_seconds=max_ttl_seconds)
    if type(envelope["schema_version"]) is not int or envelope["schema_version"] != 1:
        raise RecoveryAttestationError("receipt_schema_invalid")
    _validate_paths(envelope["allowed_paths"])
    for field in ("base_sha",):
        if not isinstance(envelope[field], str) or not _SHA40.fullmatch(envelope[field]):
            raise RecoveryAttestationError(f"{field}_invalid")
    for field in ("instruction_sha256", "evidence_sha256"):
        if not isinstance(envelope[field], str) or not _SHA64.fullmatch(envelope[field]):
            raise RecoveryAttestationError(f"{field}_invalid")
    if not isinstance(envelope["nonce"], str) or not _NONCE.fullmatch(envelope["nonce"]):
        raise RecoveryAttestationError("receipt_nonce_invalid")
    if (type(envelope["source_run_attempt"]) is not int
            or envelope["source_run_attempt"] < 1):
        raise RecoveryAttestationError("source_run_attempt_invalid")
    if envelope["result_status"] not in _ALLOWED_STATUSES:
        raise RecoveryAttestationError("receipt_result_status_invalid")
    if not isinstance(envelope["reason_code"], str) or not _SAFE_CODE.fullmatch(envelope["reason_code"]):
        raise RecoveryAttestationError("receipt_reason_code_invalid")
    identity_fields = (
        "repository", "workflow", "source_run_id", "source_run_attempt",
        "task_id", "lease_id", "base_sha", "instruction_sha256", "allowed_paths",
    )
    if any(envelope.get(field) != expected.get(field) for field in identity_fields):
        raise RecoveryAttestationError("receipt_identity_mismatch")
    return True


def verify_recovery_retry_authorization(
    approval: dict[str, Any], public_keys: Mapping[str, str], *,
    expected: Mapping[str, Any], now: datetime | None = None,
    max_ttl_seconds: int = 900,
) -> bool:
    """Verify a human-signed, task-scoped RETRY authorization; grants no other capability."""
    if not isinstance(expected, Mapping) or not isinstance(public_keys, Mapping):
        raise RecoveryAttestationError("verification_input_invalid")
    _verify_signature(approval, _RETRY_FIELDS, public_keys,
                      now=now, max_ttl_seconds=max_ttl_seconds)
    if type(approval["schema_version"]) is not int or approval["schema_version"] != 1:
        raise RecoveryAttestationError("retry_approval_schema_invalid")
    _validate_paths(approval["allowed_paths"])
    if approval["action"] != "RETRY":
        raise RecoveryAttestationError("retry_approval_action_invalid")
    if not isinstance(approval["approval_id"], str) or not approval["approval_id"].strip():
        raise RecoveryAttestationError("retry_approval_id_invalid")
    if not isinstance(approval["nonce"], str) or not _NONCE.fullmatch(approval["nonce"]):
        raise RecoveryAttestationError("retry_approval_nonce_invalid")
    if not isinstance(approval["base_sha"], str) or not _SHA40.fullmatch(approval["base_sha"]):
        raise RecoveryAttestationError("retry_approval_base_sha_invalid")
    if not isinstance(approval["failed_receipt_sha256"], str) or not _SHA64.fullmatch(approval["failed_receipt_sha256"]):
        raise RecoveryAttestationError("retry_approval_receipt_digest_invalid")
    for field in ("source_run_attempt", "proposed_retry_attempt"):
        if type(approval[field]) is not int or approval[field] < 1:
            raise RecoveryAttestationError(f"{field}_invalid")
    if any(approval.get(field) != expected.get(field) for field in _RETRY_FIELDS if field not in {
        "schema_version", "approval_id", "action", "issued_at", "expires_at", "key_id", "nonce"
    }):
        raise RecoveryAttestationError("retry_approval_scope_mismatch")
    return True
