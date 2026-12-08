"""Fail-closed bridge from Orca's durable queue to a trusted task catalog.

The bridge verifies the exact catalog instruction and path scope after claim,
then delegates execution to an explicitly supplied worker callback. It does not
load secrets, create approvals, apply patches, publish commits, or deploy.
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable


class OrcaWorkerBridgeError(RuntimeError):
    """A claimed Orca task cannot safely be handed to the worker."""


def resolve_claimed_instruction(
    task: dict[str, Any],
    catalog: dict[str, Any],
    *,
    expected_base_sha: str,
) -> tuple[str, list[str]]:
    """Resolve one task from the trusted catalog and verify its signed identity."""
    if not isinstance(task, dict) or not isinstance(catalog, dict):
        raise OrcaWorkerBridgeError("task_or_catalog_invalid")
    if (
        not isinstance(expected_base_sha, str)
        or len(expected_base_sha) != 40
        or any(char not in "0123456789abcdef" for char in expected_base_sha)
    ):
        raise OrcaWorkerBridgeError("expected_base_sha_invalid")
    if task.get("base_sha") != expected_base_sha:
        raise OrcaWorkerBridgeError("task_base_sha_mismatch")

    task_id = task.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise OrcaWorkerBridgeError("task_id_invalid")
    entries = catalog.get("tasks")
    if not isinstance(entries, list):
        raise OrcaWorkerBridgeError("catalog_tasks_invalid")
    matches = [
        item for item in entries
        if isinstance(item, dict) and item.get("id") == task_id
    ]
    if len(matches) != 1:
        raise OrcaWorkerBridgeError("catalog_task_missing_or_ambiguous")
    entry = matches[0]
    instruction = entry.get("instruction")
    catalog_paths = entry.get("allowed_paths")
    task_paths = task.get("allowed_paths")
    if not isinstance(instruction, str) or not instruction.strip():
        raise OrcaWorkerBridgeError("catalog_instruction_invalid")
    if (
        not isinstance(catalog_paths, list)
        or not catalog_paths
        or not isinstance(task_paths, list)
        or task_paths != catalog_paths
    ):
        raise OrcaWorkerBridgeError("task_path_scope_mismatch")
    for path in catalog_paths:
        if (
            not isinstance(path, str)
            or not path.startswith("tests/")
            or ".." in path.split("/")
            or "*" in path
            or "\\" in path
        ):
            raise OrcaWorkerBridgeError("test_scope_only")

    expected_digest = task.get("instruction_sha256")
    actual_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    if (
        not isinstance(expected_digest, str)
        or len(expected_digest) != 64
        or expected_digest != actual_digest
    ):
        raise OrcaWorkerBridgeError("instruction_digest_mismatch")
    return instruction, list(catalog_paths)


class OrcaWorkerBridge:
    """Claim exactly one approved task, verify its catalog identity, then execute."""

    def __init__(self, *, runtime, worker: Callable[[str, list[str]], bool]):
        if not callable(worker):
            raise ValueError("worker_callback_required")
        self.runtime = runtime
        self.worker = worker

    def run_one(
        self,
        *,
        owner: str,
        run_id: str,
        expected_base_sha: str,
        catalog: dict[str, Any],
        now=None,
    ) -> dict[str, Any]:
        _, task = self.runtime.claim(owner=owner, run_id=run_id, now=now)
        task_id = task.get("task_id")
        try:
            instruction, allowed_paths = resolve_claimed_instruction(
                task, catalog, expected_base_sha=expected_base_sha,
            )
            succeeded = self.worker(instruction, allowed_paths)
            if succeeded is not True:
                self.runtime.fail(
                    task_id=task_id, owner=owner, run_id=run_id,
                    retryable=False, now=now,
                )
                return {"status": "FAILED", "task_id": task_id, "reason": "worker_not_successful"}
            self.runtime.complete(
                task_id=task_id, owner=owner, run_id=run_id, now=now,
            )
            return {
                "status": "COMPLETED",
                "task_id": task_id,
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
            }
        except Exception:
            # Never leave a task claimed after a verification/worker error.
            # This bridge deliberately disables automatic retry until the
            # production worker's idempotency and receipt contract is verified.
            try:
                self.runtime.fail(
                    task_id=task_id, owner=owner, run_id=run_id,
                    retryable=False, now=now,
                )
            except Exception:
                pass
            raise
