"""Sign exact failed worker receipts and consume one protected retry approval.

The workflow uses the protected orca-admission environment. A RETRY approval
is one-shot and only quarantines the task in review_pending; it never dispatches
a worker, clears HOLD, applies a patch, merges, or deploys.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_recovery_attestations import _RECEIPT_FIELDS, _RETRY_FIELDS
from scripts.orca_recovery_evidence_bridge import admit_signed_recovery_retry

def _canonical(row: dict[str, Any], fields: tuple[str, ...]) -> bytes:
    return json.dumps({key: row[key] for key in fields}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).encode("utf-8")

def _sign(row: dict[str, Any], fields: tuple[str, ...], private: Ed25519PrivateKey) -> dict[str, Any]:
    return {**row, "signature": base64.b64encode(private.sign(_canonical(row, fields))).decode("ascii")}

def _private_key(pem: str) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("approval_private_key_type_invalid")
    return key

def _key_matches(private: Ed25519PrivateKey, public_keys: dict[str, str], key_id: str) -> None:
    encoded = public_keys.get(key_id)
    if not isinstance(encoded, str):
        raise ValueError("approval_key_id_not_trusted")
    expected = base64.b64decode(encoded, validate=True)
    observed = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    if len(expected) != 32 or not secrets.compare_digest(expected, observed):
        raise ValueError("approval_private_public_key_mismatch")

def sign_failed_worker_receipts(
    state: dict[str, Any], *, repository: str, workflow: str,
    source_run_id: str, source_run_attempt: int, source_sha: str,
    private: Ed25519PrivateKey, key_id: str,
    now: datetime | None = None, allow_exhausted_parent_for_child: bool = False,
) -> dict[str, Any]:
    """Create short-lived signatures only for exact failed tasks in this run."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("signing_clock_timezone_missing")
    tasks = {row.get("task_id"): row for row in state.get("tasks", []) if isinstance(row, dict)}
    signed = []
    for receipt in state.get("results", []):
        if not isinstance(receipt, dict) or receipt.get("status") != "failed":
            continue
        if (receipt.get("source_repository") != repository
                or receipt.get("source_workflow") != workflow
                or receipt.get("source_run_id") != source_run_id
                or receipt.get("source_run_attempt") != source_run_attempt
                or receipt.get("base_sha") != source_sha):
            continue
        task = tasks.get(receipt.get("task_id"))
        if (not isinstance(task, dict) or task.get("status") != "failed"
                or task.get("active_lease_id") is not None
                or type(task.get("attempts")) is not int
                or type(task.get("max_attempts")) is not int
                or (not allow_exhausted_parent_for_child
                    and task["attempts"] >= task["max_attempts"])
                or task.get("attempts") != receipt.get("attempt")
                or task.get("base_sha") != source_sha
                or not isinstance(task.get("instruction_sha256"), str)
                or not isinstance(task.get("allowed_paths"), list)
                or not task["allowed_paths"]):
            raise ValueError("failed_receipt_task_binding_invalid")
        hold = receipt.get("recovery_ai_hold")
        if (not isinstance(hold, dict) or hold.get("decision") != "HOLD"
                or hold.get("fingerprint") != receipt.get("evidence_sha256")
                or hold.get("requires_human") is not True):
            raise ValueError("failed_receipt_hold_invalid")
        row = {
            "schema_version": 1,
            "repository": repository,
            "workflow": workflow,
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "task_id": task["task_id"],
            "lease_id": receipt["lease_id"],
            "base_sha": source_sha,
            "instruction_sha256": task["instruction_sha256"],
            "allowed_paths": task["allowed_paths"],
            "result_status": "failed",
            "evidence_sha256": receipt["evidence_sha256"],
            "issued_at": current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "expires_at": (current + timedelta(minutes=50)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "key_id": key_id,
            "nonce": secrets.token_hex(16),
            "reason_code": "worker_failure_receipt",
        }
        signed.append(_sign(row, _RECEIPT_FIELDS, private))
    return {
        "schema_version": 1,
        "source": {
            "repository": repository, "workflow": workflow,
            "source_run_id": source_run_id, "source_run_attempt": source_run_attempt,
            "source_sha": source_sha,
        },
        "receipts": signed,
    }

def consume_workflow_retry(
    *, store, signed_receipt_bundle: dict[str, Any], task_id: str,
    repository: str, workflow: str, source_run_id: str,
    source_run_attempt: int, source_sha: str,
    private: Ed25519PrivateKey, public_keys: dict[str, str], key_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Sign a protected-environment RETRY approval, verify it, and CAS-consume it."""
    _key_matches(private, public_keys, key_id)
    if not isinstance(signed_receipt_bundle, dict) or signed_receipt_bundle.get("schema_version") != 1:
        raise ValueError("signed_receipt_bundle_schema_invalid")
    source = signed_receipt_bundle.get("source")
    if source != {
        "repository": repository, "workflow": workflow,
        "source_run_id": source_run_id, "source_run_attempt": source_run_attempt,
        "source_sha": source_sha,
    }:
        raise ValueError("signed_receipt_bundle_source_mismatch")
    rows = signed_receipt_bundle.get("receipts")
    matches = [row for row in rows if isinstance(row, dict) and row.get("task_id") == task_id] if isinstance(rows, list) else []
    if len(matches) != 1:
        raise ValueError("signed_failed_receipt_missing_or_ambiguous")
    ref_sha, state = store.load()
    tasks = [row for row in state.get("tasks", []) if isinstance(row, dict) and row.get("task_id") == task_id]
    if len(tasks) != 1:
        raise ValueError("retry_task_missing_or_ambiguous")
    task = tasks[0]
    if (task.get("status") != "failed" or task.get("active_lease_id") is not None
            or type(task.get("attempts")) is not int
            or type(task.get("max_attempts")) is not int
            or task["attempts"] >= task["max_attempts"]):
        raise ValueError("retry_task_not_eligible")
    current = now or datetime.now(timezone.utc)
    receipt = matches[0]
    if any(receipt.get(field) != expected for field, expected in (
        ("repository", repository), ("workflow", workflow),
        ("source_run_id", source_run_id), ("source_run_attempt", source_run_attempt),
        ("base_sha", source_sha), ("task_id", task_id),
    )):
        raise ValueError("signed_failed_receipt_source_binding_mismatch")
    approval_row = {
        "schema_version": 1,
        "approval_id": uuid.uuid4().hex,
        "action": "RETRY",
        "repository": repository,
        "workflow": workflow,
        "source_run_id": source_run_id,
        "source_run_attempt": source_run_attempt,
        "task_id": task_id,
        "failed_receipt_sha256": receipt.get("evidence_sha256"),
        "proposed_retry_attempt": task["attempts"] + 1,
        "base_sha": task.get("base_sha"),
        "allowed_paths": task.get("allowed_paths"),
        "issued_at": current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(minutes=10)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "key_id": key_id,
        "nonce": secrets.token_hex(16),
    }
    approval = _sign(approval_row, _RETRY_FIELDS, private)
    result = admit_signed_recovery_retry(
        store=store, approval=approval, signed_worker_receipt=receipt,
        public_keys=public_keys, now=current,
    )
    if result.get("status") != "RETRY_APPROVAL_CONSUMED" or result.get("review_pending") is not True:
        raise ValueError("retry_admission_result_invalid")
    return {
        **result,
        "signed_receipt_verified": True,
        "protected_environment_approval_attested": True,
        "workers_started": False,
        "repair_executed": False,
        "hold_clear_authorized": False,
        "resume_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("sign-worker-receipts", "consume-retry"), required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--source-run-id")
    parser.add_argument("--source-run-attempt", type=int)
    parser.add_argument("--source-sha")
    parser.add_argument("--workflow")
    parser.add_argument("--allow-exhausted-parent-for-child", action="store_true")
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    key_id = os.environ["ORCA_APPROVAL_KEY_ID"]
    private = _private_key(os.environ["ORCA_APPROVAL_PRIVATE_KEY_PEM"])
    public_keys = json.loads(os.environ["ORCA_APPROVAL_PUBLIC_KEYS_JSON"])
    if not isinstance(public_keys, dict) or not public_keys:
        raise SystemExit("approval_public_keys_invalid")
    _key_matches(private, public_keys, key_id)
    if args.mode == "sign-worker-receipts":
        state = json.loads(args.input.read_text(encoding="utf-8"))
        result = sign_failed_worker_receipts(
            state, repository=repository, workflow=args.workflow,
            source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
            source_sha=args.source_sha, private=private, key_id=key_id,
            allow_exhausted_parent_for_child=args.allow_exhausted_parent_for_child,
        )
    else:
        from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
        from scripts.orca_state_branch_guard import require_protected_branch
        if not args.task_id:
            raise SystemExit("task_id_required")
        bundle = json.loads(args.input.read_text(encoding="utf-8"))
        branch = os.environ.get("ORCA_STATE_BRANCH", "orca-state")
        require_protected_branch(
            repository=repository, branch=branch, token=os.environ["GITHUB_TOKEN"])
        store = GitHubMultiLeaseStateStore(
            token=os.environ["GITHUB_TOKEN"], repository=repository,
            branch=branch,
            path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
        )
        result = consume_workflow_retry(
            store=store, signed_receipt_bundle=bundle, task_id=args.task_id,
            repository=repository, workflow=args.workflow,
            source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
            source_sha=args.source_sha, private=private, public_keys=public_keys,
            key_id=key_id,
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in (
        "status", "task_id", "signed_receipt_verified", "protected_environment_approval_attested",
        "workers_started", "repair_executed", "review_pending", "execution_authorized",
        "hold_clear_authorized", "patch_authorized", "merge_deploy_authorized",
    ) if key in result}, sort_keys=True))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
