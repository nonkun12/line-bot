"""Signed, atomic admission of exactly three tasks into the independent multi-lease queue.

This only records queued work. It never starts workers, applies patches, merges, or deploys.
"""
from __future__ import annotations

import json
import os
import hashlib

from scripts.orca_approval_verifier import verify_ed25519_approval
from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_queue import validate_state
from scripts.orca_state_branch_guard import require_protected_branch


def _json_env(name):
    try:
        value = json.loads(os.environ[name])
    except (KeyError, json.JSONDecodeError):
        raise SystemExit(name + "_invalid") from None
    return value


def main():
    tasks = _json_env("ORCA_MULTI_LEASE_TASKS_JSON")
    approvals = _json_env("ORCA_MULTI_LEASE_APPROVALS_JSON")
    catalog = _json_env("AUTONOMOUS_LOOP_TASK_CATALOG")
    keys = _json_env("ORCA_APPROVAL_PUBLIC_KEYS_JSON")
    if not isinstance(tasks, list) or len(tasks) != 3:
        raise SystemExit("exactly_three_tasks_required")
    if not isinstance(approvals, list) or len(approvals) != 3:
        raise SystemExit("exactly_three_approvals_required")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise SystemExit("task_catalog_invalid")
    if not isinstance(keys, dict):
        raise SystemExit("approval_keys_invalid")

    expected_sha = os.environ.get("GITHUB_SHA", "")
    if len(expected_sha) != 40:
        raise SystemExit("trusted_main_sha_invalid")
    entries = {row.get("id"): row for row in catalog["tasks"] if isinstance(row, dict)}
    prepared = []
    seen = set()
    for task, approval in zip(tasks, approvals):
        if not isinstance(task, dict) or not isinstance(approval, dict):
            raise SystemExit("task_or_approval_invalid")
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or task_id in seen:
            raise SystemExit("task_id_invalid_or_reused")
        seen.add(task_id)
        entry = entries.get(task_id)
        if not isinstance(entry, dict) or entry.get("execution_approved") is not True:
            raise SystemExit("catalog_task_not_execution_approved:" + task_id)
        instruction = entry.get("instruction")
        paths = entry.get("allowed_paths")
        digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest() if isinstance(instruction, str) else None
        if (not isinstance(paths, list) or not paths or task.get("allowed_paths") != paths
                or task.get("instruction_sha256") != digest
                or task.get("base_sha") != expected_sha):
            raise SystemExit("catalog_scope_or_base_mismatch:" + task_id)
        scoped = {
            "task_id": task_id, "base_sha": expected_sha,
            "allowed_paths": paths, "instruction_sha256": digest,
        }
        if verify_ed25519_approval(approval, scoped, keys) is not True:
            raise SystemExit("approval_rejected:" + task_id)
        prepared.append({
            **scoped, "status": "queued", "attempts": 0, "max_attempts": 1,
            "active_lease_id": None, "approval": approval,
        })

    require_protected_branch(
        repository=os.environ["GITHUB_REPOSITORY"],
        branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
        token=os.environ["GITHUB_TOKEN"],
    )
    store = GitHubMultiLeaseStateStore(
        token=os.environ["GITHUB_TOKEN"],
        repository=os.environ["GITHUB_REPOSITORY"],
        branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
        path="state/multi-lease-queue.json",
    )
    ref_sha, state = store.load()
    if state["global_hold"] or state["emergency_stop"]:
        raise SystemExit("multi_lease_queue_held")
    existing = {row["task_id"] for row in state["tasks"]}
    if any(row["task_id"] in existing for row in prepared):
        raise SystemExit("task_already_present")
    updated = dict(state)
    updated["tasks"] = state["tasks"] + prepared
    updated["revision"] = state["revision"] + 1
    validate_state(updated)
    store.commit(expected_ref_sha=ref_sha, new_state=updated)
    print(json.dumps({
        "status": "THREE_TASKS_ADMITTED_PENDING_WORKER_DISPATCH",
        "task_ids": [row["task_id"] for row in prepared],
        "queue_revision": updated["revision"],
        "execution_started": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
