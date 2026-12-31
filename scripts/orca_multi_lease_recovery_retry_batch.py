"""Atomic Recovery AI admission for an exact failed three-worker batch.

This stage consumes three task-bound Ed25519 retry approvals in one queue CAS.
It deliberately does not make tasks worker-claimable or authorize execution.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_retry_batch_admission import prepare_retry_batch_consumption
from scripts.orca_recovery_attestations import verify_signed_worker_receipt
from scripts.orca_signed_retry_admission import build_signed_retry_admission
from scripts.orca_state_branch_guard import require_protected_branch


class RecoveryRetryBatchError(ValueError):
    """The exact source run cannot be safely admitted as one retry batch."""


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_private_key(pem: str, public_keys: dict[str, str], key_id: str) -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
        encoded = public_keys.get(key_id)
        expected = base64.b64decode(encoded, validate=True) if isinstance(encoded, str) else b""
        observed = key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    except Exception:
        raise RecoveryRetryBatchError("approval_key_material_invalid") from None
    if not isinstance(key, Ed25519PrivateKey) or len(expected) != 32 or not secrets.compare_digest(expected, observed):
        raise RecoveryRetryBatchError("approval_key_pair_mismatch")
    return key


def consume_exact_three_worker_retry(
    *, store: Any, evidence: dict[str, Any], hold: dict[str, Any],
    receipt_bundle: dict[str, Any], public_keys: dict[str, str],
    private_key: Ed25519PrivateKey, key_id: str, repository: str,
    source_run_id: str, source_run_attempt: int, source_sha: str,
    artifact_sha256: str, recovery_evidence_sha256: str,
    source_workflow: str = ".github/workflows/orca-three-worker-goal-runtime.yml",
    now: datetime | None = None,
) -> dict[str, Any]:
    if source_workflow not in {
        ".github/workflows/distributed-autonomous-loop.yml",
        ".github/workflows/orca-three-worker-goal-runtime.yml",
    }:
        raise RecoveryRetryBatchError("source_workflow_untrusted")
    expected_source = {
        "repository": repository,
        "workflow": source_workflow,
        "run_id": source_run_id,
        "run_attempt": source_run_attempt,
        "base_sha": source_sha,
    }
    if not isinstance(evidence, dict) or evidence.get("source") != expected_source:
        raise RecoveryRetryBatchError("source_evidence_identity_mismatch")
    if not isinstance(receipt_bundle, dict) or receipt_bundle.get("source") != {
        "repository": repository, "workflow": expected_source["workflow"],
        "source_run_id": source_run_id, "source_run_attempt": source_run_attempt,
        "source_sha": source_sha,
    }:
        raise RecoveryRetryBatchError("signed_receipt_source_mismatch")
    if (
        not isinstance(hold, dict) or hold.get("status") != "REVIEW_REQUIRED"
        or hold.get("mode") != "READ_ONLY" or hold.get("source") != expected_source
        or hold.get("retry_authorized") is not False
        or hold.get("hold_clear_authorized") is not False
        or hold.get("execution_authorized") is not False
        or hold.get("patch_authorized") is not False
    ):
        raise RecoveryRetryBatchError("recovery_hold_evidence_invalid")

    queue, results = evidence.get("queue"), evidence.get("results")
    failed, signed = hold.get("failed_receipts"), receipt_bundle.get("receipts")
    if (
        not isinstance(queue, dict) or queue.get("branch") != "orca-state"
        or queue.get("path") != "state/multi-lease-queue.json"
        or type(queue.get("revision")) is not int
        or not isinstance(results, list) or len(results) != 3
        or not isinstance(failed, list) or len(failed) != 3
        or not isinstance(signed, list) or len(signed) != 3
    ):
        raise RecoveryRetryBatchError("retry_batch_requires_exact_three_failures")
    task_ids = [row.get("task_id") for row in results if isinstance(row, dict)]
    if (
        len(task_ids) != 3 or len(set(task_ids)) != 3
        or any(row.get("status") != "failed" for row in results)
        or {row.get("task_id") for row in failed if isinstance(row, dict)} != set(task_ids)
        or {row.get("task_id") for row in signed if isinstance(row, dict)} != set(task_ids)
    ):
        raise RecoveryRetryBatchError("retry_batch_task_outcomes_not_exact_three_failures")

    ref_sha, state = store.load()
    if state.get("revision") != queue["revision"]:
        raise RecoveryRetryBatchError("retry_batch_queue_revision_mismatch")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise RecoveryRetryBatchError("timezone_aware_clock_required")
    current = current.astimezone(timezone.utc)
    signed_by_task = {row["task_id"]: row for row in signed}
    task_by_id = {row.get("task_id"): row for row in state.get("tasks", []) if isinstance(row, dict)}
    bindings, admissions = [], []
    for task_id in sorted(task_ids):
        receipt = signed_by_task[task_id]
        task = task_by_id.get(task_id)
        if not isinstance(task, dict):
            raise RecoveryRetryBatchError("retry_batch_task_missing")
        expected_receipt = {
            "repository": repository, "workflow": expected_source["workflow"],
            "source_run_id": source_run_id, "source_run_attempt": source_run_attempt,
            "task_id": task_id, "lease_id": receipt.get("lease_id"),
            "base_sha": source_sha, "instruction_sha256": task.get("instruction_sha256"),
            "allowed_paths": task.get("allowed_paths"),
        }
        try:
            verify_signed_worker_receipt(receipt, public_keys, expected=expected_receipt, now=current)
        except Exception as exc:
            raise RecoveryRetryBatchError("signed_worker_receipt_rejected:" + type(exc).__name__) from None
        if receipt.get("result_status") != "failed":
            raise RecoveryRetryBatchError("signed_worker_receipt_not_failed")
        bindings.append({
            "source_repository": repository, "source_workflow": expected_source["workflow"],
            "source_run_id": source_run_id, "source_run_attempt": source_run_attempt,
            "source_sha": source_sha, "artifact_sha256": artifact_sha256,
            "task_id": task_id, "lease_id": receipt["lease_id"],
            "queue_revision": queue["revision"],
            "recovery_evidence_sha256": recovery_evidence_sha256,
        })

    for binding in bindings:
        admissions.append(build_signed_retry_admission(
            binding, private_key, key_id=key_id, ttl_seconds=900, now=current,
            approval_id=uuid.uuid4().hex, nonce=secrets.token_hex(16),
        ))
    updated = prepare_retry_batch_consumption(
        state, admissions, bindings, public_keys,
        expected_task_ids=sorted(task_ids), now=current,
        create_child_tasks=True, private_key=private_key, key_id=key_id,
        recovery_evidence_sha256=recovery_evidence_sha256,
    )
    commit_sha = store.commit(expected_ref_sha=ref_sha, new_state=updated)
    readback_ref, readback = store.load()
    if readback_ref != commit_sha or readback.get("revision") != updated["revision"]:
        raise RecoveryRetryBatchError("retry_batch_durable_readback_mismatch")
    tasks_by_id = {row.get("task_id"): row for row in readback.get("tasks", [])}
    child_ids = []
    for task_id in task_ids:
        parent = tasks_by_id.get(task_id)
        child_id = next((row.get("child_task_id") for row in readback.get("consumed_retry_approvals", [])
                         if row.get("task_id") == task_id), None)
        child = tasks_by_id.get(child_id)
        original_parent = task_by_id.get(task_id)
        if (not isinstance(parent, dict) or not isinstance(original_parent, dict)
                or parent.get("status") != "failed"
                or parent.get("attempts") != original_parent.get("attempts")
                or parent.get("max_attempts") != original_parent.get("max_attempts")
                or parent.get("base_sha") != original_parent.get("base_sha")
                or parent.get("active_lease_id") is not None
                or not isinstance(child, dict) or child.get("status") != "queued"
                or child.get("recovery_parent_task_id") != task_id
                or child.get("max_attempts") != 1):
            raise RecoveryRetryBatchError("child_task_durable_readback_mismatch")
        child_ids.append(child_id)
    if len(set(child_ids)) != 3:
        raise RecoveryRetryBatchError("child_task_set_not_exact_three")
    return {
        "status": "THREE_SIGNED_CHILD_TASKS_QUEUED",
        "parent_task_ids": sorted(task_ids), "child_task_ids": sorted(child_ids),
        "queue_revision": readback["revision"],
        "queue_commit_sha": commit_sha, "workers_started": False,
        "repair_executed": False, "review_pending": True,
        "execution_authorized": False, "hold_clear_authorized": False,
        "patch_authorized": False, "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--hold", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-workflow", default=".github/workflows/orca-three-worker-goal-runtime.yml")
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    branch = os.environ.get("ORCA_STATE_BRANCH", "orca-state")
    key_id = os.environ["ORCA_APPROVAL_KEY_ID"]
    public_keys = json.loads(os.environ["ORCA_APPROVAL_PUBLIC_KEYS_JSON"])
    if not isinstance(public_keys, dict) or not public_keys:
        raise SystemExit("approval_public_keys_invalid")
    private_key = _load_private_key(os.environ["ORCA_APPROVAL_PRIVATE_KEY_PEM"], public_keys, key_id)
    require_protected_branch(repository=repository, branch=branch, token=os.environ["GITHUB_TOKEN"])
    store = GitHubMultiLeaseStateStore(
        token=os.environ["GITHUB_TOKEN"], repository=repository, branch=branch,
        path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
    )
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    hold = json.loads(args.hold.read_text(encoding="utf-8"))
    receipts = json.loads(args.receipts.read_text(encoding="utf-8"))
    result = consume_exact_three_worker_retry(
        store=store, evidence=evidence, hold=hold, receipt_bundle=receipts,
        public_keys=public_keys, private_key=private_key, key_id=key_id,
        repository=repository, source_run_id=args.source_run_id,
        source_run_attempt=args.source_run_attempt, source_sha=args.source_sha,
        artifact_sha256=_file_sha256(args.receipts),
        recovery_evidence_sha256=_file_sha256(args.hold),
        source_workflow=args.source_workflow,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
