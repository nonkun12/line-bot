"""Validate an independently dispatched GitHub Actions worker run identity.

The parent run ID is never accepted as a worker identity. Callers must obtain
this record from the GitHub Actions API after dispatch and before admitting
the worker receipt into the canonical queue.
"""
from __future__ import annotations

import re
from typing import Any


class ChildWorkerRunError(ValueError):
    """A dispatched child workflow run is not an admissible worker."""


_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
_SHA = re.compile(r"[0-9a-f]{40}")
_REPOSITORY = "nonkun12/line-bot"
_WORKFLOW_PATH = ".github/workflows/orca-independent-worker.yml"


def validate_child_worker_run(
    run: Any, *, repository: str = _REPOSITORY, repository_id: int,
    expected_sha: str, expected_ref: str, parent_run_id: str,
    expected_task_id: str, expected_lease_id: str,
) -> dict[str, Any]:
    """Return a normalized proof only for one completed, exact child run.

    The GitHub API run object is untrusted input. Inputs are compared with
    values independently held by the parent; the child's own outputs cannot
    choose its repository, workflow, SHA, task, or lease.
    """
    if not isinstance(run, dict):
        raise ChildWorkerRunError("child_run_object_invalid")
    run_id = run.get("id")
    run_attempt = run.get("run_attempt")
    if type(run_id) is not int or not _RUN_ID.fullmatch(str(run_id)):
        raise ChildWorkerRunError("child_run_id_invalid")
    if str(run_id) == parent_run_id:
        raise ChildWorkerRunError("child_run_is_parent")
    if type(run_attempt) is not int or run_attempt < 1:
        raise ChildWorkerRunError("child_run_attempt_invalid")
    run_repository = run.get("repository")
    if not isinstance(run_repository, dict):
        raise ChildWorkerRunError("child_run_repository_mismatch")
    if run_repository.get("full_name") != repository:
        raise ChildWorkerRunError("child_run_repository_mismatch")
    if type(run_repository.get("id")) is not int or run_repository.get("id") != repository_id:
        raise ChildWorkerRunError("child_run_repository_id_mismatch")
    if type(repository_id) is not int or repository_id <= 0:
        raise ChildWorkerRunError("child_run_repository_id_mismatch")
    if run.get("path") != _WORKFLOW_PATH:
        raise ChildWorkerRunError("child_run_workflow_mismatch")
    if run.get("event") != "workflow_dispatch":
        raise ChildWorkerRunError("child_run_event_mismatch")
    if run.get("head_branch") != expected_ref.removeprefix("refs/heads/"):
        raise ChildWorkerRunError("child_run_branch_mismatch")
    if run.get("head_sha") != expected_sha or not _SHA.fullmatch(expected_sha):
        raise ChildWorkerRunError("child_run_sha_mismatch")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise ChildWorkerRunError("child_run_not_successful")
    if not isinstance(expected_task_id, str) or not expected_task_id:
        raise ChildWorkerRunError("child_run_task_binding_invalid")
    if not isinstance(expected_lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_lease_id):
        raise ChildWorkerRunError("child_run_lease_binding_invalid")
    return {
        "run_id": str(run_id),
        "run_attempt": run_attempt,
        "repository": repository,
        "repository_id": repository_id,
        "workflow_path": _WORKFLOW_PATH,
        "event": "workflow_dispatch",
        "ref": expected_ref,
        "head_sha": expected_sha,
        "task_id": expected_task_id,
        "lease_id": expected_lease_id,
        "conclusion": "success",
    }
