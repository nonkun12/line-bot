"""Task-bound, single-use Ed25519 authorization for repair-only Recovery children.

This permission is deliberately separate from retry/resume/HOLD-clear authority.
It permits one bounded repair child to run while its parent remains held; it
never authorizes normal task execution, patch application, merge, or deployment.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_FIELDS = (
    "schema_version", "scope", "approval_id", "nonce", "parent_task_id",
    "child_task_id", "base_sha", "allowed_paths", "instruction_sha256",
    "repair_patch_sha256", "source_evidence_sha256", "recovery_evidence_sha256",
    "queue_ref_sha", "queue_revision", "max_executions", "issued_at",
    "expires_at", "key_id",
)


class RepairChildAuthorizationError(ValueError):
    """Repair-only authorization is malformed, expired, untrusted, or mismatched."""


def _canonical(value: dict[str, Any]) -> bytes:
    if not isinstance(value, dict) or set(value) != set(_FIELDS) | {"signature"}:
        raise RepairChildAuthorizationError("repair_authorization_fields_invalid")
    return json.dumps(
        {key: value[key] for key in _FIELDS},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def _validate_bindings(bindings: dict[str, Any]) -> None:
    if not isinstance(bindings, dict) or set(bindings) != {
        "parent_task_id", "child_task_id", "base_sha", "allowed_paths",
        "instruction_sha256", "repair_patch_sha256", "source_evidence_sha256",
        "recovery_evidence_sha256", "queue_ref_sha", "queue_revision",
    }:
        raise RepairChildAuthorizationError("repair_authorization_binding_fields_invalid")
    for key in ("parent_task_id", "child_task_id"):
        if not isinstance(bindings[key], str) or not _ID.fullmatch(bindings[key]):
            raise RepairChildAuthorizationError("repair_authorization_task_identity_invalid")
    if not bindings["child_task_id"].startswith(bindings["parent_task_id"] + "-r"):
        raise RepairChildAuthorizationError("repair_authorization_child_lineage_invalid")
    if not isinstance(bindings["base_sha"], str) or not _SHA40.fullmatch(bindings["base_sha"]):
        raise RepairChildAuthorizationError("repair_authorization_base_sha_invalid")
    paths = bindings["allowed_paths"]
    if (not isinstance(paths, list) or len(paths) != 1
            or not isinstance(paths[0], str) or not paths[0].startswith("tests/")
            or ".." in paths[0].split("/") or "*" in paths[0] or "\\\\" in paths[0]):
        raise RepairChildAuthorizationError("repair_authorization_scope_not_test_only")
    for key in ("instruction_sha256", "repair_patch_sha256",
                "source_evidence_sha256", "recovery_evidence_sha256"):
        if not isinstance(bindings[key], str) or not _SHA64.fullmatch(bindings[key]):
            raise RepairChildAuthorizationError("repair_authorization_digest_invalid")
    if not isinstance(bindings["queue_ref_sha"], str) or not _SHA40.fullmatch(bindings["queue_ref_sha"]):
        raise RepairChildAuthorizationError("repair_authorization_queue_ref_invalid")
    if type(bindings["queue_revision"]) is not int or bindings["queue_revision"] < 0:
        raise RepairChildAuthorizationError("repair_authorization_queue_revision_invalid")


def build_signed_repair_child_authorization(
    bindings: dict[str, Any], private_key: Ed25519PrivateKey, *,
    key_id: str, ttl_seconds: int = 900, now: datetime | None = None,
    approval_id: str | None = None, nonce: str | None = None,
) -> dict[str, Any]:
    """Sign one test-only repair authorization; never signs resume/HOLD-clear."""
    _validate_bindings(bindings)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise RepairChildAuthorizationError("repair_authorization_signing_key_invalid")
    if not isinstance(key_id, str) or not _ID.fullmatch(key_id):
        raise RepairChildAuthorizationError("repair_authorization_key_id_invalid")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
        raise RepairChildAuthorizationError("repair_authorization_ttl_invalid")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise RepairChildAuthorizationError("repair_authorization_timezone_required")
    current = current.astimezone(timezone.utc)
    approval_id = str(uuid.uuid4()) if approval_id is None else approval_id
    nonce = str(uuid.uuid4()) if nonce is None else nonce
    if not isinstance(approval_id, str) or not _ID.fullmatch(approval_id):
        raise RepairChildAuthorizationError("repair_authorization_id_invalid")
    if not isinstance(nonce, str) or not _ID.fullmatch(nonce):
        raise RepairChildAuthorizationError("repair_authorization_nonce_invalid")
    result = {
        "schema_version": 1, "scope": "repair_only",
        "approval_id": approval_id, "nonce": nonce, **bindings,
        "max_executions": 1,
        "issued_at": current.isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "key_id": key_id, "signature": "",
    }
    result["signature"] = base64.b64encode(private_key.sign(_canonical(result))).decode("ascii")
    return result


def verify_signed_repair_child_authorization(
    authorization: dict[str, Any], expected: dict[str, Any],
    public_keys: dict[str, str], *, now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> bool:
    """Verify exact task/evidence binding and one-execution repair-only scope."""
    _validate_bindings(expected)
    try:
        payload = _canonical(authorization)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, RepairChildAuthorizationError):
            raise
        raise RepairChildAuthorizationError("repair_authorization_payload_invalid") from None
    if authorization["schema_version"] != 1 or type(authorization["schema_version"]) is not int:
        raise RepairChildAuthorizationError("repair_authorization_schema_invalid")
    if (authorization["scope"] != "repair_only"
            or type(authorization["max_executions"]) is not int
            or authorization["max_executions"] != 1):
        raise RepairChildAuthorizationError("repair_authorization_scope_invalid")
    if type(authorization["queue_revision"]) is not int:
        raise RepairChildAuthorizationError("repair_authorization_queue_revision_invalid")
    for key, value in expected.items():
        if authorization[key] != value:
            raise RepairChildAuthorizationError("repair_authorization_binding_mismatch")
    for key in ("approval_id", "nonce", "key_id"):
        if not isinstance(authorization[key], str) or not _ID.fullmatch(authorization[key]):
            raise RepairChildAuthorizationError("repair_authorization_identifier_invalid")
    current = now or (clock() if clock else datetime.now(timezone.utc))
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise RepairChildAuthorizationError("repair_authorization_clock_invalid")
    try:
        issued = datetime.fromisoformat(authorization["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(authorization["expires_at"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise RepairChildAuthorizationError("repair_authorization_timestamp_invalid") from None
    if issued.tzinfo is None or expires.tzinfo is None:
        raise RepairChildAuthorizationError("repair_authorization_timezone_missing")
    current = current.astimezone(timezone.utc)
    issued, expires = issued.astimezone(timezone.utc), expires.astimezone(timezone.utc)
    ttl = (expires - issued).total_seconds()
    if issued > current or expires <= current or ttl <= 0 or ttl > 900:
        raise RepairChildAuthorizationError("repair_authorization_expired_or_ttl_invalid")
    if not isinstance(public_keys, dict):
        raise RepairChildAuthorizationError("repair_authorization_keys_invalid")
    encoded = public_keys.get(authorization["key_id"])
    try:
        key = base64.b64decode(encoded, validate=True)
        signature = base64.b64decode(authorization["signature"], validate=True)
        if len(key) != 32 or len(signature) != 64:
            raise ValueError("ed25519_length_invalid")
        Ed25519PublicKey.from_public_bytes(key).verify(signature, payload)
    except (TypeError, ValueError, binascii.Error, InvalidSignature):
        raise RepairChildAuthorizationError("repair_authorization_signature_invalid") from None
    return True
