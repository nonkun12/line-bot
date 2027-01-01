"""CAS-reconcile exactly three expired leases from one completed source run.

This records immutable expiry receipts and Recovery AI HOLD only. It never
creates child tasks, consumes approvals, dispatches workers, or grants authority.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_queue import (
    MultiLeaseError,
    expire_source_run_leases,
    validate_state,
)
from scripts.orca_state_branch_guard import require_protected_branch


def reconcile_expired_source_run(
    *, store, source_run_id: str, source_run_attempt: int,
    source_workflow: str, source_repository: str, source_sha: str, now=None,
) -> dict:
    if (not isinstance(source_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
            or type(source_run_attempt) is not int or source_run_attempt < 1
            or source_workflow != ".github/workflows/distributed-autonomous-loop.yml"
            or source_repository.count("/") != 1
            or not re.fullmatch(r"[0-9a-f]{40}", source_sha)):
        raise MultiLeaseError("source_run_expiry_identity_invalid")

    ref_sha, state = store.load()
    validate_state(state)
    matching = [
        row for row in state["leases"].values()
        if isinstance(row, dict) and row.get("source_run_id") == source_run_id
    ]
    if not matching:
        # A single-worker source run has no multi-lease batch to reconcile.
        # This is a read-only non-applicability result, not a failed recovery.
        return {
            "schema_version": 1,
            "status": "NOT_MULTI_LEASE_SOURCE",
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "source_workflow": source_workflow,
            "source_repository": source_repository,
            "source_sha": source_sha,
            "lease_count": 0,
            "workers_started": False,
            "retry_authorized": False,
            "resume_authorized": False,
            "hold_clear_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }
    if len(matching) != 3:
        raise MultiLeaseError("source_run_expiry_requires_exact_three_leases")
    task_ids = [row.get("task_id") for row in matching]
    if any(not isinstance(task_id, str) or not task_id for task_id in task_ids):
        raise MultiLeaseError("source_run_expiry_task_identity_invalid")

    updated = expire_source_run_leases(
        state,
        expected_revision=state["revision"],
        source_run_id=source_run_id,
        source_run_attempt=source_run_attempt,
        source_workflow=source_workflow,
        source_repository=source_repository,
        base_sha=source_sha,
        task_ids=task_ids,
        now=now,
    )
    commit_sha = store.commit(expected_ref_sha=ref_sha, new_state=updated)
    readback_ref, readback = store.load()
    if readback_ref != commit_sha or readback != updated:
        raise MultiLeaseError("source_run_expiry_durable_readback_mismatch")
    receipts = [
        row for row in readback["results"]
        if row.get("source_run_id") == source_run_id
        and row.get("source_run_attempt") == source_run_attempt
        and row.get("status") == "expired"
    ]
    if len(receipts) != 3 or {row.get("task_id") for row in receipts} != set(task_ids):
        raise MultiLeaseError("source_run_expiry_receipt_readback_incomplete")
    return {
        "schema_version": 1,
        "status": "THREE_EXPIRED_LEASES_RECONCILED_HOLD",
        "source_run_id": source_run_id,
        "source_run_attempt": source_run_attempt,
        "source_workflow": source_workflow,
        "source_repository": source_repository,
        "source_sha": source_sha,
        "task_ids": sorted(task_ids),
        "receipt_count": len(receipts),
        "queue_revision": readback["revision"],
        "queue_ref_sha": readback_ref,
        "queue_commit_sha": commit_sha,
        "workers_started": False,
        "retry_authorized": False,
        "resume_authorized": False,
        "hold_clear_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-workflow", default=".github/workflows/distributed-autonomous-loop.yml")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence-output", type=Path, required=True)
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    branch = os.environ.get("ORCA_STATE_BRANCH", "orca-state")
    require_protected_branch(repository=repository, branch=branch, token=token)
    store = GitHubMultiLeaseStateStore(
        token=token, repository=repository, branch=branch,
        path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
    )
    result = reconcile_expired_source_run(
        store=store,
        source_run_id=args.source_run_id,
        source_run_attempt=args.source_run_attempt,
        source_workflow=args.source_workflow,
        source_repository=repository,
        source_sha=args.source_sha,
        now=datetime.now(timezone.utc),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    if result.get("status") == "NOT_MULTI_LEASE_SOURCE":
        print(json.dumps(result, sort_keys=True))
        return 0
    _, durable_state = store.load()
    matching_receipts = [
        row for row in durable_state["results"]
        if row.get("source_run_id") == args.source_run_id
        and row.get("source_run_attempt") == args.source_run_attempt
        and row.get("base_sha") == args.source_sha
        and row.get("status") == "expired"
    ]
    if len(matching_receipts) != 3 or {row.get("task_id") for row in matching_receipts} != set(result["task_ids"]):
        raise MultiLeaseError("source_run_expiry_evidence_readback_incomplete")
    evidence = {
        "schema_version": 1,
        "source": {
            "repository": repository,
            "run_id": args.source_run_id,
            "run_attempt": args.source_run_attempt,
            "workflow": args.source_workflow,
            "base_sha": args.source_sha,
        },
        "queue": {
            "branch": branch,
            "path": os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
            "ref_sha": result["queue_commit_sha"],
            "revision": durable_state["revision"],
        },
        "results": matching_receipts,
        "worker_outcomes": {},
        "execution_authorized": False,
        "retry_authorized": False,
        "hold_clear_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
    args.evidence_output.parent.mkdir(parents=True, exist_ok=True)
    args.evidence_output.write_text(
        json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
