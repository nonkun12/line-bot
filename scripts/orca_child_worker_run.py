"""Validate the identity and task binding of an independently dispatched worker run."""
from __future__ import annotations

import re
from typing import Any


class ChildWorkerRunError(ValueError):
    """A dispatched child workflow run is not an admissible worker."""


_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
_SHA = re.compile(r"[0-9a-f]{40}")
_REPOSITORY = "nonkun12/line-bot"
_WORKFLOW_PATH = ".github/workflows/orca-independent-worker.yml"


def validate_child_worker_run_identity(
    run: Any, *, repository: str = _REPOSITORY, repository_id: int,
    expected_sha: str, expected_ref: str, parent_run_id: str,
    require_success: bool = True,
) -> dict[str, Any]:
    """Validate immutable Actions metadata before inspecting task receipts."""
    if not isinstance(run, dict):
        raise ChildWorkerRunError("child_run_object_invalid")
    run_id, run_attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or not _RUN_ID.fullmatch(str(run_id)):
        raise ChildWorkerRunError("child_run_id_invalid")
    if str(run_id) == parent_run_id:
        raise ChildWorkerRunError("child_run_is_parent")
    if type(run_attempt) is not int or run_attempt < 1:
        raise ChildWorkerRunError("child_run_attempt_invalid")
    run_repository = run.get("repository")
    if not isinstance(run_repository, dict) or run_repository.get("full_name") != repository:
        raise ChildWorkerRunError("child_run_repository_mismatch")
    if (type(repository_id) is not int or repository_id <= 0
            or type(run_repository.get("id")) is not int
            or run_repository.get("id") != repository_id):
        raise ChildWorkerRunError("child_run_repository_id_mismatch")
    if run.get("path") != _WORKFLOW_PATH:
        raise ChildWorkerRunError("child_run_workflow_mismatch")
    if run.get("event") != "workflow_dispatch":
        raise ChildWorkerRunError("child_run_event_mismatch")
    if run.get("head_branch") != expected_ref.removeprefix("refs/heads/"):
        raise ChildWorkerRunError("child_run_branch_mismatch")
    if run.get("head_sha") != expected_sha or not _SHA.fullmatch(expected_sha):
        raise ChildWorkerRunError("child_run_sha_mismatch")
    if require_success:
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            raise ChildWorkerRunError("child_run_not_successful")
    elif not (run.get("status") in {"queued", "in_progress"}
              or (run.get("status") == "completed" and run.get("conclusion") == "success")):
        raise ChildWorkerRunError("child_run_not_executable")
    return {
        "run_id": str(run_id), "run_attempt": run_attempt,
        "repository": repository, "repository_id": repository_id,
        "workflow_path": _WORKFLOW_PATH, "event": "workflow_dispatch",
        "ref": expected_ref, "head_sha": expected_sha,
        "status": run.get("status"), "conclusion": run.get("conclusion"),
        "run_started_at": run.get("run_started_at"),
        "updated_at": run.get("updated_at"),
        "display_title": run.get("display_title"),
    }


def bind_child_worker_task(
    run_proof: dict[str, Any], *, task_id: str, lease_id: str,
) -> dict[str, Any]:
    """Bind a verified child run to the task/lease in its canonical queue receipt."""
    if not isinstance(run_proof, dict) or not _RUN_ID.fullmatch(str(run_proof.get("run_id", ""))):
        raise ChildWorkerRunError("child_run_proof_invalid")
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", task_id):
        raise ChildWorkerRunError("child_run_task_binding_invalid")
    if not isinstance(lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", lease_id):
        raise ChildWorkerRunError("child_run_lease_binding_invalid")
    return {**run_proof, "task_id": task_id, "lease_id": lease_id}


def validate_child_worker_run(
    run: Any, *, repository: str = _REPOSITORY, repository_id: int,
    expected_sha: str, expected_ref: str, parent_run_id: str,
    expected_task_id: str, expected_lease_id: str,
) -> dict[str, Any]:
    """Compatibility wrapper for callers that already know task and lease."""
    proof = validate_child_worker_run_identity(
        run, repository=repository, repository_id=repository_id,
        expected_sha=expected_sha, expected_ref=expected_ref,
        parent_run_id=parent_run_id,
    )
    return bind_child_worker_task(
        proof, task_id=expected_task_id, lease_id=expected_lease_id,
    )
