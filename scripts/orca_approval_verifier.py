"""Ed25519 verification for one-time, task-scoped Orca approvals."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class ApprovalVerificationError(ValueError):
    """An approval is malformed, untrusted, expired, or outside its scope."""


_BASE_SIGNED_FIELDS = (
    "schema_version", "approval_id", "task_id", "base_sha",
    "allowed_paths", "instruction_sha256", "issued_at", "expires_at", "key_id",
)
_RETRY_IDENTITY_FIELDS = (
    "logical_task_id", "source_task_id", "retry_authorization_id",
)
_SIGNED_FIELDS = _BASE_SIGNED_FIELDS + _RETRY_IDENTITY_FIELDS
_EVIDENCE_SIGNED_FIELDS = _SIGNED_FIELDS + ("source_evidence_sha256",)
_WORKER_EVIDENCE_SIGNED_FIELDS = _EVIDENCE_SIGNED_FIELDS + ("source_worker_run_id",)


def canonical_payload(approval: dict[str, Any]) -> bytes:
    if not isinstance(approval, dict):
        raise ApprovalVerificationError("approval_fields_invalid")
    keys = set(approval)
    if keys == set(_BASE_SIGNED_FIELDS) | {"signature"}:
        fields = _BASE_SIGNED_FIELDS
    elif keys == set(_SIGNED_FIELDS) | {"signature"}:
        fields = _SIGNED_FIELDS
    elif keys == set(_EVIDENCE_SIGNED_FIELDS) | {"signature"}:
        fields = _EVIDENCE_SIGNED_FIELDS
    elif keys == set(_WORKER_EVIDENCE_SIGNED_FIELDS) | {"signature"}:
        fields = _WORKER_EVIDENCE_SIGNED_FIELDS
    else:
        raise ApprovalVerificationError("approval_fields_invalid")
    unsigned = {key: approval[key] for key in fields}
    return json.dumps(
        unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ApprovalVerificationError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ApprovalVerificationError(f"{field}_invalid") from None
    if parsed.tzinfo is None:
        raise ApprovalVerificationError(f"{field}_timezone_missing")
    return parsed.astimezone(timezone.utc)


def verify_ed25519_approval(
    approval: dict[str, Any],
    task: dict[str, Any],
    public_keys: dict[str, str],
    *,
    now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    max_ttl_seconds: int = 3600,
) -> bool:
    if not isinstance(task, dict) or not isinstance(public_keys, dict):
        raise ApprovalVerificationError("verification_input_invalid")
    try:
        payload = canonical_payload(approval)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ApprovalVerificationError):
            raise
        raise ApprovalVerificationError("approval_payload_invalid") from None

    if type(approval["schema_version"]) is not int or approval["schema_version"] != 1:
        raise ApprovalVerificationError("approval_schema_invalid")
    extended_identity = "logical_task_id" in approval
    for key in ("approval_id", "task_id", "key_id"):
        if not isinstance(approval[key], str) or not approval[key].strip():
            raise ApprovalVerificationError(f"{key}_invalid")
    if extended_identity:
        for key in ("logical_task_id",):
            if not isinstance(approval[key], str) or not approval[key].strip():
                raise ApprovalVerificationError(f"{key}_invalid")
        for key in ("source_task_id", "retry_authorization_id"):
            if not isinstance(approval[key], str):
                raise ApprovalVerificationError(f"{key}_invalid")
    base_sha = approval["base_sha"]
    if not isinstance(base_sha, str) or len(base_sha) != 40 or any(c not in "0123456789abcdef" for c in base_sha):
        raise ApprovalVerificationError("base_sha_invalid")

    paths = approval["allowed_paths"]
    if not isinstance(paths, list) or not paths:
        raise ApprovalVerificationError("allowed_paths_invalid")
    for path in paths:
        if (not isinstance(path, str) or not path.startswith("tests/")
                or ".." in path.split("/") or "*" in path or "\\" in path):
            raise ApprovalVerificationError("test_scope_only")
    instruction_sha256 = approval["instruction_sha256"]
    if (not isinstance(instruction_sha256, str)
            or len(instruction_sha256) != 64
            or any(char not in "0123456789abcdef" for char in instruction_sha256)):
        raise ApprovalVerificationError("instruction_sha256_invalid")
    task_id = task.get("task_id")
    retry_scope_required = (
        task.get("logical_task_id", task_id) != task_id
        or bool(task.get("source_task_id", ""))
        or bool(task.get("retry_authorization_id", ""))
    )
    if retry_scope_required and not extended_identity:
        raise ApprovalVerificationError("approval_fields_invalid")
    evidence_bound = "source_evidence_sha256" in approval
    if retry_scope_required and not evidence_bound:
        raise ApprovalVerificationError("approval_source_evidence_binding_missing")
    if evidence_bound:
        digest = approval.get("source_evidence_sha256")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            raise ApprovalVerificationError("source_evidence_sha256_invalid")
    worker_run_bound = "source_worker_run_id" in approval
    if worker_run_bound and (
        not isinstance(approval["source_worker_run_id"], str)
        or not __import__("re").fullmatch(r"[1-9][0-9]{0,19}:[1-3]", approval["source_worker_run_id"])
    ):
        raise ApprovalVerificationError("source_worker_run_id_invalid")
    identity_mismatch = False
    if extended_identity:
        identity_mismatch = (
            approval["logical_task_id"] != task.get("logical_task_id", task_id)
            or approval["source_task_id"] != task.get("source_task_id", "")
            or approval["retry_authorization_id"] != task.get("retry_authorization_id", "")
        )
    if evidence_bound:
        identity_mismatch = identity_mismatch or (
            approval["source_evidence_sha256"] != task.get("source_evidence_sha256")
        )
    if worker_run_bound:
        identity_mismatch = identity_mismatch or (
            approval["source_worker_run_id"] != task.get("source_worker_run_id")
        )
    if (approval["task_id"] != task_id
            or identity_mismatch
            or base_sha != task.get("base_sha")
            or paths != task.get("allowed_paths")
            or instruction_sha256 != task.get("instruction_sha256")):
        raise ApprovalVerificationError("approval_scope_mismatch")

    current = now or (clock() if clock else datetime.now(timezone.utc))
    if current.tzinfo is None:
        raise ApprovalVerificationError("verification_clock_timezone_missing")
    current = current.astimezone(timezone.utc)
    issued = _timestamp(approval["issued_at"], "issued_at")
    expires = _timestamp(approval["expires_at"], "expires_at")
    ttl = (expires - issued).total_seconds()
    if issued > current or ttl <= 0 or ttl > max_ttl_seconds or expires <= current:
        raise ApprovalVerificationError("approval_expired_or_ttl_invalid")

    encoded_key = public_keys.get(approval["key_id"])
    if not isinstance(encoded_key, str) or not encoded_key:
        raise ApprovalVerificationError("approval_key_untrusted")
    try:
        key_bytes = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(approval["signature"], validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("invalid_ed25519_length")
        public_key = Ed25519PublicKey.from_public_bytes(key_bytes)
        public_key.verify(signature, payload)
    except (ValueError, binascii.Error, InvalidSignature):
        raise ApprovalVerificationError("approval_signature_invalid") from None
    return True


def build_ed25519_verifier(public_keys: dict[str, str], *, clock=None):
    """Return the callback expected by scripts.orca_queue_engine.enqueue."""
    def verifier(approval: dict[str, Any], task: dict[str, Any]) -> bool:
        return verify_ed25519_approval(approval, task, public_keys, clock=clock)
    return verifier
