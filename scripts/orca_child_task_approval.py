"""Versioned Ed25519 approvals for Recovery-created child tasks.

A child approval is distinct from the failed parent's worker receipt and binds
its parent task, parent lease, failure evidence, Recovery evidence, queue
revision, and the child's exact execution scope.
"""
from __future__ import annotations

import base64
import binascii
import copy
import json
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

FIELDS = (
    "schema_version", "approval_id", "task_id", "base_sha", "allowed_paths",
    "instruction_sha256", "parent_task_id", "parent_lease_id",
    "failed_receipt_sha256", "recovery_evidence_sha256", "queue_revision",
    "issued_at", "expires_at", "key_id", "nonce",
)
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class ChildTaskApprovalError(ValueError):
    """A child task approval is malformed, untrusted, or out of scope."""


def _canonical(value: dict[str, Any]) -> bytes:
    if not isinstance(value, dict) or set(value) != set(FIELDS) | {"signature"}:
        raise ChildTaskApprovalError("child_approval_fields_invalid")
    for field in FIELDS:
        item = value[field]
        if isinstance(item, str):
            if not item.isascii():
                raise ChildTaskApprovalError("child_approval_non_ascii")
        elif field == "allowed_paths":
            if not isinstance(item, list) or any(not isinstance(p, str) or not p.isascii() for p in item):
                raise ChildTaskApprovalError("child_approval_paths_invalid")
        elif type(item) is not int:
            raise ChildTaskApprovalError("child_approval_scalar_invalid")
    return json.dumps({k: value[k] for k in FIELDS}, sort_keys=True, separators=(",", ":")).encode()


def _validate_scope(task: Mapping[str, Any]) -> None:
    if not isinstance(task.get("task_id"), str) or not _ID.fullmatch(task["task_id"]):
        raise ChildTaskApprovalError("child_task_id_invalid")
    if not isinstance(task.get("base_sha"), str) or not _SHA40.fullmatch(task["base_sha"]):
        raise ChildTaskApprovalError("child_base_sha_invalid")
    paths = task.get("allowed_paths")
    if (not isinstance(paths, list) or not paths or len(paths) != len(set(paths))
            or any(not isinstance(p, str) or not p.startswith("tests/") or ".." in p.split("/")
                   or "*" in p or "\\" in p for p in paths)):
        raise ChildTaskApprovalError("child_path_scope_invalid")
    digest = task.get("instruction_sha256")
    if not isinstance(digest, str) or not _SHA64.fullmatch(digest):
        raise ChildTaskApprovalError("child_instruction_digest_invalid")


def build_child_task_approval(
    task: dict[str, Any], *, parent_task_id: str, parent_lease_id: str,
    failed_receipt_sha256: str, recovery_evidence_sha256: str,
    queue_revision: int, private_key: Ed25519PrivateKey, key_id: str,
    now: datetime | None = None, ttl_seconds: int = 900,
) -> dict[str, Any]:
    _validate_scope(task)
    if (not isinstance(parent_task_id, str) or not _ID.fullmatch(parent_task_id)
            or not isinstance(parent_lease_id, str) or not _SHA64.fullmatch(parent_lease_id)
            or not isinstance(failed_receipt_sha256, str) or not _SHA64.fullmatch(failed_receipt_sha256)
            or not isinstance(recovery_evidence_sha256, str) or not _SHA64.fullmatch(recovery_evidence_sha256)
            or type(queue_revision) is not int or queue_revision < 0):
        raise ChildTaskApprovalError("child_parent_binding_invalid")
    if not isinstance(private_key, Ed25519PrivateKey) or not isinstance(key_id, str) or not _ID.fullmatch(key_id):
        raise ChildTaskApprovalError("child_signing_key_invalid")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
        raise ChildTaskApprovalError("child_approval_ttl_invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ChildTaskApprovalError("child_approval_clock_invalid")
    current = current.astimezone(timezone.utc)
    envelope = {
        "schema_version": 2, "approval_id": uuid.uuid4().hex,
        "task_id": task["task_id"], "base_sha": task["base_sha"],
        "allowed_paths": copy.deepcopy(task["allowed_paths"]),
        "instruction_sha256": task["instruction_sha256"],
        "parent_task_id": parent_task_id, "parent_lease_id": parent_lease_id,
        "failed_receipt_sha256": failed_receipt_sha256,
        "recovery_evidence_sha256": recovery_evidence_sha256,
        "queue_revision": queue_revision,
        "issued_at": current.isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "key_id": key_id, "nonce": secrets.token_hex(16), "signature": "",
    }
    envelope["signature"] = base64.b64encode(private_key.sign(_canonical(envelope))).decode("ascii")
    return envelope


def verify_child_task_approval(
    approval: dict[str, Any], task: dict[str, Any], public_keys: Mapping[str, str], *,
    now: datetime | None = None, max_ttl_seconds: int = 900,
) -> bool:
    payload = _canonical(approval)
    _validate_scope(task)
    if type(approval["schema_version"]) is not int or approval["schema_version"] != 2:
        raise ChildTaskApprovalError("child_approval_schema_invalid")
    for field in ("approval_id", "task_id", "parent_task_id", "key_id"):
        if not isinstance(approval[field], str) or not _ID.fullmatch(approval[field]):
            raise ChildTaskApprovalError("child_approval_identity_invalid")
    if (approval["task_id"] != task["task_id"] or approval["base_sha"] != task["base_sha"]
            or approval["allowed_paths"] != task["allowed_paths"]
            or approval["instruction_sha256"] != task["instruction_sha256"]
            or approval["parent_task_id"] != task.get("recovery_parent_task_id")
            or approval["parent_lease_id"] != task.get("recovery_source_lease_id")
            or approval["failed_receipt_sha256"] != task.get("recovery_source_evidence_sha256")
            or approval["recovery_evidence_sha256"] != task.get("recovery_evidence_sha256")
            or approval["queue_revision"] != task.get("recovery_queue_revision")):
        raise ChildTaskApprovalError("child_approval_scope_mismatch")
    for field in ("parent_lease_id", "failed_receipt_sha256", "recovery_evidence_sha256"):
        if not isinstance(approval[field], str) or not _SHA64.fullmatch(approval[field]):
            raise ChildTaskApprovalError("child_approval_digest_invalid")
    if type(approval["queue_revision"]) is not int or approval["queue_revision"] < 0:
        raise ChildTaskApprovalError("child_approval_revision_invalid")
    nonce = approval["nonce"]
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ChildTaskApprovalError("child_approval_nonce_invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ChildTaskApprovalError("child_approval_clock_invalid")
    current = current.astimezone(timezone.utc)
    try:
        issued = datetime.fromisoformat(approval["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ChildTaskApprovalError("child_approval_timestamp_invalid") from None
    if issued.tzinfo is None or expires.tzinfo is None:
        raise ChildTaskApprovalError("child_approval_timezone_missing")
    ttl = (expires - issued).total_seconds()
    if issued > current or expires <= current or ttl <= 0 or ttl > max_ttl_seconds:
        raise ChildTaskApprovalError("child_approval_expired_or_ttl_invalid")
    encoded = public_keys.get(approval["key_id"]) if isinstance(public_keys, Mapping) else None
    try:
        key = base64.b64decode(encoded, validate=True)
        signature = base64.b64decode(approval["signature"], validate=True)
        if len(key) != 32 or len(signature) != 64:
            raise ValueError("bad_key_length")
        Ed25519PublicKey.from_public_bytes(key).verify(signature, payload)
    except (TypeError, ValueError, binascii.Error, InvalidSignature):
        raise ChildTaskApprovalError("child_approval_signature_invalid") from None
    return True


def make_child_task(
    parent: dict[str, Any], *, parent_lease_id: str, failed_receipt_sha256: str,
    recovery_evidence_sha256: str, queue_revision: int, private_key: Ed25519PrivateKey,
    key_id: str, now: datetime | None = None,
) -> dict[str, Any]:
    _validate_scope(parent)
    if parent.get("status") != "failed" or parent.get("active_lease_id") is not None:
        raise ChildTaskApprovalError("child_parent_not_failed_or_lease_active")
    child_id = "recovery-" + uuid.uuid4().hex
    child = {
        "task_id": child_id, "base_sha": parent["base_sha"],
        "status": "queued", "attempts": 0, "max_attempts": 1,
        "active_lease_id": None,
        "instruction_sha256": parent["instruction_sha256"],
        "allowed_paths": copy.deepcopy(parent["allowed_paths"]),
        "recovery_parent_task_id": parent["task_id"],
        "recovery_source_lease_id": parent_lease_id,
        "recovery_source_evidence_sha256": failed_receipt_sha256,
        "recovery_evidence_sha256": recovery_evidence_sha256,
        "recovery_queue_revision": queue_revision,
        "recovery_human_approved_readmission": False,
    }
    child["approval"] = build_child_task_approval(
        child, parent_task_id=parent["task_id"], parent_lease_id=parent_lease_id,
        failed_receipt_sha256=failed_receipt_sha256,
        recovery_evidence_sha256=recovery_evidence_sha256,
        queue_revision=queue_revision, private_key=private_key, key_id=key_id, now=now,
    )
    return child
