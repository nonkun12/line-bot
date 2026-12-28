"""Validate a single workflow_dispatch task approval against the final runtime queue.

The workflow_dispatch approval is an explicit owner action, but it is only valid
for one exact queued task, one base commit, one sorted test-path set, and the
exact normalized instruction. This module never creates or broadens a queue.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


class ExecutionApprovalError(ValueError):
    """The requested task-bound execution approval is invalid."""


_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")


def canonical_allowed_paths_sha256(paths: list[str]) -> str:
    if not isinstance(paths, list) or not paths:
        raise ExecutionApprovalError("approval_allowed_paths_invalid")
    if any(
        not isinstance(path, str)
        or not path.startswith("tests/")
        or ".." in path.split("/")
        or "*" in path
        or "\\" in path
        for path in paths
    ):
        raise ExecutionApprovalError("approval_test_scope_only")
    canonical = json.dumps(
        sorted(paths), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def validate_task_bound_approval(
    queue: dict[str, Any],
    *,
    decision: str,
    task_id: str,
    allowed_paths_sha256: str,
    instruction_sha256: str,
    approval_base_sha: str,
    workflow_sha: str,
) -> dict[str, Any]:
    if decision != "APPROVE_EXECUTION":
        raise ExecutionApprovalError("execution_approval_denied")
    if not isinstance(queue, dict) or not isinstance(queue.get("tasks"), list):
        raise ExecutionApprovalError("runtime_queue_invalid")
    tasks = queue["tasks"]
    if len(tasks) != 1 or not isinstance(tasks[0], dict):
        raise ExecutionApprovalError("exactly_one_runtime_task_required")
    task = tasks[0]
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ExecutionApprovalError("approval_task_id_invalid")
    if task.get("id") != task_id:
        raise ExecutionApprovalError("approval_task_id_mismatch")
    instruction = task.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        raise ExecutionApprovalError("runtime_task_instruction_invalid")
    paths = task.get("allowed_paths")
    computed_paths = canonical_allowed_paths_sha256(paths)
    if not isinstance(allowed_paths_sha256, str) or not _DIGEST.fullmatch(allowed_paths_sha256):
        raise ExecutionApprovalError("approval_allowed_paths_digest_invalid")
    if computed_paths != allowed_paths_sha256:
        raise ExecutionApprovalError("approval_allowed_paths_digest_mismatch")
    computed_instruction = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    if not isinstance(instruction_sha256, str) or not _DIGEST.fullmatch(instruction_sha256):
        raise ExecutionApprovalError("approval_instruction_digest_invalid")
    if computed_instruction != instruction_sha256:
        raise ExecutionApprovalError("approval_instruction_digest_mismatch")
    if (
        not isinstance(workflow_sha, str)
        or not _SHA.fullmatch(workflow_sha)
        or not isinstance(approval_base_sha, str)
        or not _SHA.fullmatch(approval_base_sha)
        or approval_base_sha != workflow_sha
    ):
        raise ExecutionApprovalError("approval_base_sha_mismatch")
    return {
        "status": "APPROVED",
        "task_id": task_id,
        "base_sha": workflow_sha,
        "allowed_paths_sha256": computed_paths,
        "instruction_sha256": computed_instruction,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", required=True, type=Path)
    parser.add_argument("--decision", required=True)
    parser.add_argument("--task-id", default="")
    parser.add_argument("--allowed-paths-sha256", default="")
    parser.add_argument("--instruction-sha256", default="")
    parser.add_argument("--base-sha", default="")
    parser.add_argument("--workflow-sha", required=True)
    args = parser.parse_args()
    try:
        queue = json.loads(args.queue.read_text(encoding="utf-8"))
        result = validate_task_bound_approval(
            queue,
            decision=args.decision,
            task_id=args.task_id,
            allowed_paths_sha256=args.allowed_paths_sha256,
            instruction_sha256=args.instruction_sha256,
            approval_base_sha=args.base_sha,
            workflow_sha=args.workflow_sha,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ExecutionApprovalError) as exc:
        reason = str(exc) if isinstance(exc, ExecutionApprovalError) else "runtime_queue_unreadable"
        print(f"EXECUTION_APPROVAL=BLOCKED reason={reason}")
        return 1
    print("EXECUTION_APPROVAL=APPROVED " + json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
