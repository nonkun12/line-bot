"""Create one task-scoped Ed25519 approval using a local private key.

This utility signs only an explicitly supplied task descriptor. It does not
claim, enqueue, execute, publish, apply, merge, or deploy any task.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import canonical_payload


_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")


class TaskApprovalSigningError(ValueError):
    """The task descriptor or local signing key is invalid."""


def load_ed25519_private_key(path: str | Path) -> Ed25519PrivateKey:
    """Load an unencrypted PEM key or a raw 32-byte Ed25519 private key."""
    key_path = Path(path)
    try:
        raw = key_path.read_bytes()
    except OSError:
        raise TaskApprovalSigningError("private_key_unreadable") from None
    try:
        if raw.startswith(b"-----BEGIN"):
            key = serialization.load_pem_private_key(raw, password=None)
        else:
            if len(raw) != 32:
                raise TaskApprovalSigningError("private_key_format_invalid")
            key = Ed25519PrivateKey.from_private_bytes(raw)
    except TaskApprovalSigningError:
        raise
    except (TypeError, ValueError):
        raise TaskApprovalSigningError("private_key_format_invalid") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise TaskApprovalSigningError("private_key_type_invalid")
    return key


def build_signed_task_approval(
    task: dict[str, Any],
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    ttl_seconds: int = 1800,
    now: datetime | None = None,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Sign exactly the fields consumed by orca_approval_verifier."""
    if not isinstance(task, dict) or not isinstance(private_key, Ed25519PrivateKey):
        raise TaskApprovalSigningError("signing_input_invalid")
    task_id = task.get("task_id")
    base_sha = task.get("base_sha")
    paths = task.get("allowed_paths")
    instruction_sha = task.get("instruction_sha256")
    logical_task = task.get("logical_task_id", task_id)
    source_task = task.get("source_task_id", "")
    retry_authorization = task.get("retry_authorization_id", "")
    source_evidence_sha256 = task.get("source_evidence_sha256")
    source_worker_run_id = task.get("source_worker_run_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise TaskApprovalSigningError("task_id_invalid")
    if not isinstance(base_sha, str) or not _SHA40.fullmatch(base_sha):
        raise TaskApprovalSigningError("base_sha_invalid")
    if (not isinstance(paths, list) or not paths
            or any(not isinstance(p, str) or not p.startswith("tests/")
                   or ".." in p.split("/") or "*" in p or "\\" in p
                   for p in paths)
            or len(paths) != len(set(paths))):
        raise TaskApprovalSigningError("test_scope_only")
    if not isinstance(instruction_sha, str) or not _SHA64.fullmatch(instruction_sha):
        raise TaskApprovalSigningError("instruction_sha256_invalid")
    if not isinstance(logical_task, str) or not logical_task.strip():
        raise TaskApprovalSigningError("logical_task_id_invalid")
    if not isinstance(source_task, str) or not isinstance(retry_authorization, str):
        raise TaskApprovalSigningError("retry_identity_fields_invalid")
    if source_evidence_sha256 is not None and (
        not isinstance(source_evidence_sha256, str) or not _SHA64.fullmatch(source_evidence_sha256)
    ):
        raise TaskApprovalSigningError("source_evidence_sha256_invalid")
    if source_task and source_evidence_sha256 is None:
        raise TaskApprovalSigningError("retry_source_evidence_binding_required")
    if source_worker_run_id is not None and (
        not isinstance(source_worker_run_id, str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}:[1-3]", source_worker_run_id)
    ):
        raise TaskApprovalSigningError("source_worker_run_id_invalid")
    if not isinstance(key_id, str) or not key_id.strip():
        raise TaskApprovalSigningError("key_id_invalid")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
        raise TaskApprovalSigningError("ttl_seconds_invalid")

    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise TaskApprovalSigningError("timezone_aware_time_required")
    current = current.astimezone(timezone.utc)
    identifier = str(uuid.uuid4()) if approval_id is None else approval_id
    if not isinstance(identifier, str) or not identifier.strip():
        raise TaskApprovalSigningError("approval_id_invalid")

    approval = {
        "schema_version": 1,
        "approval_id": identifier,
        "task_id": task_id,
        "logical_task_id": logical_task,
        "source_task_id": source_task,
        "retry_authorization_id": retry_authorization,
        "base_sha": base_sha,
        "allowed_paths": list(paths),
        "instruction_sha256": instruction_sha,
        "issued_at": current.isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "key_id": key_id,
        "signature": "",
    }
    if source_evidence_sha256 is not None:
        approval["source_evidence_sha256"] = source_evidence_sha256
    if source_worker_run_id is not None:
        approval["source_worker_run_id"] = source_worker_run_id
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload(approval))
    ).decode("ascii")
    return approval


def write_approval_file(approval: dict[str, Any], output: str | Path) -> Path:
    """Create a new approval file with owner-only permissions; never overwrite."""
    target = Path(output)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(approval, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
    except FileExistsError:
        raise TaskApprovalSigningError("output_already_exists") from None
    except OSError:
        raise TaskApprovalSigningError("approval_output_write_failed") from None
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-json", required=True, help="JSON task descriptor")
    parser.add_argument("--private-key", required=True, help="Local Ed25519 PEM or raw 32-byte key")
    parser.add_argument("--key-id", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ttl-seconds", type=int, default=1800)
    args = parser.parse_args(argv)
    try:
        task = json.loads(Path(args.task_json).read_text(encoding="utf-8"))
        approval = build_signed_task_approval(
            task, load_ed25519_private_key(args.private_key),
            key_id=args.key_id, ttl_seconds=args.ttl_seconds,
        )
        path = write_approval_file(approval, args.output)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("task_descriptor_unreadable_or_invalid") from None
    except TaskApprovalSigningError as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps({"approval_id": approval["approval_id"], "output": str(path)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
