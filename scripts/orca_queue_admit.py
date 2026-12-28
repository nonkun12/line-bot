"""Manual, fail-closed admission of one signed task into Orca's durable queue.

This entrypoint only admits a task. It never claims work, starts a worker,
applies patches, merges, or deploys.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from typing import Any

from scripts.orca_approval_verifier import (
    ApprovalVerificationError, build_ed25519_verifier,
)
from scripts.orca_github_queue_store import GitHubQueueStateStore, QueueStoreError
from scripts.orca_queue_runtime import OrcaQueueRuntime
from scripts.orca_state_branch_guard import (
    OrcaStateBranchGuardError, require_protected_branch,
)


class AdmissionError(ValueError):
    """A task cannot be admitted to the durable Orca queue."""


_ALLOWED_TASK_FIELDS = {
    "task_id", "base_sha", "allowed_paths", "instruction_sha256",
}


def admit_task(
    *, task: dict[str, Any], approval: dict[str, Any], catalog: dict[str, Any],
    runtime: OrcaQueueRuntime, expected_base_sha: str,
    now: datetime | None = None,
) -> str:
    """Validate catalog identity and signed scope, then perform one durable CAS admission."""
    if not isinstance(task, dict) or set(task) - _ALLOWED_TASK_FIELDS:
        raise AdmissionError("admission_task_fields_invalid")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise AdmissionError("admission_catalog_invalid")
    if (not isinstance(expected_base_sha, str) or len(expected_base_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in expected_base_sha)
            or task.get("base_sha") != expected_base_sha):
        raise AdmissionError("admission_base_sha_mismatch")

    matches = [
        item for item in catalog["tasks"]
        if isinstance(item, dict) and item.get("id") == task.get("task_id")
    ]
    if len(matches) != 1:
        raise AdmissionError("admission_catalog_task_missing_or_ambiguous")
    entry = matches[0]
    instruction = entry.get("instruction")
    paths = entry.get("allowed_paths")
    if entry.get("execution_approved") is not True:
        raise AdmissionError("admission_catalog_execution_not_approved")
    if not isinstance(instruction, str) or not instruction.strip():
        raise AdmissionError("admission_catalog_instruction_invalid")
    if not isinstance(paths, list) or task.get("allowed_paths") != paths:
        raise AdmissionError("admission_catalog_path_scope_mismatch")
    import hashlib
    digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    if task.get("instruction_sha256") != digest:
        raise AdmissionError("admission_catalog_instruction_digest_mismatch")

    # OrcaQueueRuntime performs signature/scope/expiry/replay checks and the
    # one-time approval consumption in the same durable state transition.
    # Retry policy is not part of the signed payload. Keep it fixed at one
    # attempt instead of accepting an unsigned caller-controlled value.
    return runtime.admit({**task, "max_attempts": 1}, approval, now=now)


def _json_object_from_env(name: str) -> dict[str, Any]:
    raw = os.environ.get(name, "")
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise AdmissionError(name.lower() + "_invalid_json") from None
    if not isinstance(value, dict):
        raise AdmissionError(name.lower() + "_must_be_object")
    return value



def _safe_diagnostic_reason(exc: Exception) -> str:
    """Return only fixed-format codes from trusted internal exception types."""
    safe_types = (
        AdmissionError, ApprovalVerificationError, QueueStoreError,
        OrcaStateBranchGuardError,
    )
    if isinstance(exc, safe_types):
        candidate = str(exc)
        if candidate and len(candidate) <= 120 and all(
            char.islower() or char.isdigit() or char == "_"
            for char in candidate
        ):
            return candidate
    return "admission_runtime_failed"

def main() -> int:
    try:
        task = _json_object_from_env("ORCA_ADMISSION_TASK_JSON")
        approval = _json_object_from_env("ORCA_ADMISSION_APPROVAL_JSON")
        catalog_path = os.environ.get(
            "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
        )
        try:
            with open(catalog_path, encoding="utf-8") as handle:
                catalog = json.load(handle)
        except (OSError, UnicodeError, ValueError):
            raise AdmissionError("admission_catalog_unavailable") from None
        keys = _json_object_from_env("ORCA_APPROVAL_PUBLIC_KEYS_JSON")
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
        base_sha = os.environ.get("GITHUB_SHA", "").strip()
        if not token or not repository:
            raise AdmissionError("admission_github_identity_missing")
        require_protected_branch(
            repository=repository,
            branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            token=token,
        )
        store = GitHubQueueStateStore(
            token=token,
            repository=repository,
            branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            path=os.environ.get("ORCA_STATE_PATH", "state/queue.json"),
        )
        runtime = OrcaQueueRuntime(
            store=store, approval_verifier=build_ed25519_verifier(keys),
        )
        commit_sha = admit_task(
            task=task, approval=approval, catalog=catalog,
            runtime=runtime, expected_base_sha=base_sha,
        )
        print(json.dumps({
            "status": "ADMITTED",
            "task_id": task["task_id"],
            "approval_id": approval.get("approval_id"),
            "queue_commit_sha": commit_sha,
            "execution_started": False,
            "patch_authorized": False,
            "deploy_authorized": False,
        }, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "BLOCKED",
            "exception_type": type(exc).__name__,
            "reason_code": _safe_diagnostic_reason(exc),
            "queue_write_authorized": False,
            "execution_started": False,
            "patch_authorized": False,
            "deploy_authorized": False,
        }, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
