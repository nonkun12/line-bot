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
            or ".." in paths[0].split("/") or "*" in paths[0] or "\\" in paths[0]):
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




def _validate_parent_recovery_evidence(
    *, state: dict[str, Any], queue_ref_sha: str, expected: dict[str, Any],
) -> None:
    """Rebuild Recovery HOLD from the authoritative queue before permit consumption."""
    try:
        from scripts.orca_multi_lease_recovery import (
            PARENT_TASK_IDS, _failed_parent_evidence, build_recovery_readback,
        )
        if expected["parent_task_id"] not in PARENT_TASK_IDS:
            raise ValueError("parent_not_in_recovery_set")
        receipt = _failed_parent_evidence(state, expected["parent_task_id"])
        if receipt.get("evidence_sha256") != expected["source_evidence_sha256"]:
            raise ValueError("source_evidence_mismatch")
        evidence, hold = build_recovery_readback(
            state=state, queue_ref_sha=queue_ref_sha,
            repository=receipt["source_repository"],
        )
        if (hold.get("evidence_sha256") != expected["recovery_evidence_sha256"]
                or hold.get("status") != "REVIEW_REQUIRED"
                or hold.get("requires_human") is not True
                or any(hold.get(key) is not False for key in (
                    "retry_authorized", "hold_clear_authorized",
                    "execution_authorized", "patch_authorized", "merge_deploy_authorized",
                ))):
            raise ValueError("recovery_hold_mismatch")
        source_rows = evidence.get("results")
        if not isinstance(source_rows, list) or not any(
            isinstance(row, dict)
            and row.get("task_id") == expected["parent_task_id"]
            and row.get("evidence_sha256") == expected["source_evidence_sha256"]
            for row in source_rows
        ):
            raise ValueError("source_receipt_not_in_rebuilt_evidence")
    except Exception:
        raise RepairChildAuthorizationError(
            "repair_authorization_parent_hold_revalidation_failed"
        ) from None



def _validate_consumption_marker(marker: dict[str, Any], *, now: datetime | None = None) -> None:
    required = {
        "approval_id", "nonce", "parent_task_id", "child_task_id",
        "repair_patch_sha256", "source_evidence_sha256",
        "recovery_evidence_sha256", "consumed_at",
    }
    if not isinstance(marker, dict) or set(marker) != required:
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    for key in ("approval_id", "nonce", "parent_task_id", "child_task_id"):
        if not isinstance(marker[key], str) or not _ID.fullmatch(marker[key]):
            raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    if not marker["child_task_id"].startswith(marker["parent_task_id"] + "-r"):
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    for key in ("repair_patch_sha256", "source_evidence_sha256", "recovery_evidence_sha256"):
        if not isinstance(marker[key], str) or not _SHA64.fullmatch(marker[key]):
            raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    try:
        consumed_at = datetime.fromisoformat(marker["consumed_at"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid") from None
    if consumed_at.tzinfo is None:
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")
    if consumed_at.astimezone(timezone.utc) > current.astimezone(timezone.utc) + timedelta(minutes=1):
        raise RepairChildAuthorizationError("repair_authorization_consumption_marker_invalid")


def consume_repair_child_authorization(
    *,
    store: Any,
    authorization: dict[str, Any],
    expected: dict[str, Any],
    public_keys: dict[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify and durably consume one permit before a repair child is launched.

    The permit is bound to the exact queue snapshot used for consumption.
    A GitHub-backed store must provide load() and commit() with ref-SHA CAS.
    The marker is appended to the same queue document and read back before
    returning. Any STOP/HOLD, stale snapshot, conflict, or replay fails closed.
    """
    verify_signed_repair_child_authorization(
        authorization, expected, public_keys, now=now,
    )
    if not callable(getattr(store, "load", None)) or not callable(getattr(store, "commit", None)):
        raise RepairChildAuthorizationError("repair_authorization_durable_store_required")
    try:
        ref_sha, state = store.load()
    except Exception:
        raise RepairChildAuthorizationError("repair_authorization_queue_read_failed") from None
    if (
        ref_sha != expected["queue_ref_sha"]
        or not isinstance(state, dict)
        or state.get("revision") != expected["queue_revision"]
    ):
        raise RepairChildAuthorizationError("repair_authorization_queue_snapshot_stale")
    if state.get("emergency_stop") is not False or state.get("global_hold") is not False:
        raise RepairChildAuthorizationError("repair_authorization_stop_or_global_hold")
    _validate_parent_recovery_evidence(
        state=state, queue_ref_sha=ref_sha, expected=expected,
    )
    consumed = state.get("repair_child_authorizations", [])
    if not isinstance(consumed, list):
        raise RepairChildAuthorizationError("repair_authorization_consumption_state_invalid")
    for row in consumed:
        _validate_consumption_marker(row, now=now)
    approval_id = authorization["approval_id"]
    nonce = authorization["nonce"]
    if any(row.get("approval_id") == approval_id or row.get("nonce") == nonce for row in consumed):
        raise RepairChildAuthorizationError("repair_authorization_replay")
    marker = {
        "approval_id": approval_id,
        "nonce": nonce,
        "parent_task_id": authorization["parent_task_id"],
        "child_task_id": authorization["child_task_id"],
        "repair_patch_sha256": authorization["repair_patch_sha256"],
        "source_evidence_sha256": authorization["source_evidence_sha256"],
        "recovery_evidence_sha256": authorization["recovery_evidence_sha256"],
        "consumed_at": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    updated = dict(state)
    updated["repair_child_authorizations"] = [*consumed, marker]
    updated["revision"] = state["revision"] + 1
    try:
        committed_ref_sha = store.commit(expected_ref_sha=ref_sha, new_state=updated)
        readback_ref_sha, readback = store.load()
    except Exception:
        raise RepairChildAuthorizationError("repair_authorization_consumption_cas_failed") from None
    records = readback.get("repair_child_authorizations") if isinstance(readback, dict) else None
    try:
        if isinstance(records, list):
            for row in records:
                _validate_consumption_marker(row, now=now)
    except RepairChildAuthorizationError:
        raise RepairChildAuthorizationError(
            "repair_authorization_consumption_readback_failed"
        ) from None
    if (
        not isinstance(committed_ref_sha, str)
        or not _SHA40.fullmatch(committed_ref_sha)
        or readback_ref_sha != committed_ref_sha
        or not isinstance(readback, dict)
        or readback.get("revision") != expected["queue_revision"] + 1
        or readback.get("emergency_stop") is not False
        or readback.get("global_hold") is not False
        or not isinstance(records, list)
        or records.count(marker) != 1
        or sum(
            1 for row in records
            if isinstance(row, dict) and (
                row.get("approval_id") == approval_id or row.get("nonce") == nonce
            )
        ) != 1
    ):
        raise RepairChildAuthorizationError("repair_authorization_consumption_readback_failed")
    return {
        "status": "CONSUMED",
        "approval_id": approval_id,
        "nonce": nonce,
        "child_task_id": authorization["child_task_id"],
        "repair_patch_sha256": authorization["repair_patch_sha256"],
        "execution_authorized": True,
        "patch_authorized": False,
        "retry_authorized": False,
        "resume_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
