"""Validate three independent GitHub Actions child-worker run identities."""
from __future__ import annotations

import re
from typing import Any, Iterable


class IndependentWorkerRunError(ValueError):
    """The child workflow runs do not prove three independent workers."""


_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RUN_ID = re.compile(r"^[1-9][0-9]{0,19}$")
_WORKFLOW_PATH = ".github/workflows/orca-independent-worker.yml"


def validate_three_child_runs(
    runs: Iterable[dict[str, Any]], *,
    repository: str,
    workflow_id: int,
    expected_sha: str,
    expected_branch: str,
    task_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """Validate records fetched from the GitHub Actions Runs API, not self-reported IDs."""
    expected_tasks = list(task_ids)
    if (not isinstance(repository, str) or not re.fullmatch(r"[^/]+/[^/]+", repository)
            or type(workflow_id) is not int or workflow_id <= 0
            or not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_sha)
            or not isinstance(expected_branch, str) or not expected_branch
            or len(expected_tasks) != 3 or len(set(expected_tasks)) != 3
            or any(not isinstance(task, str) or not _TASK_ID.fullmatch(task) for task in expected_tasks)):
        raise IndependentWorkerRunError("independent_worker_expected_identity_invalid")

    rows = list(runs)
    if len(rows) != 3 or any(not isinstance(row, dict) for row in rows):
        raise IndependentWorkerRunError("independent_worker_run_count_invalid")

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_tasks: set[str] = set()
    for row in rows:
        raw_id = row.get("id")
        run_id = str(raw_id) if type(raw_id) is int or isinstance(raw_id, str) else ""
        attempt = row.get("run_attempt")
        display_title = row.get("display_title")
        task_id = display_title[len("ASDI Worker: "):] if isinstance(display_title, str) and display_title.startswith("ASDI Worker: ") else ""
        repository_row = row.get("repository")
        head_repository = row.get("head_repository")
        if (not _RUN_ID.fullmatch(run_id) or run_id in seen_ids
                or type(attempt) is not int or attempt < 1):
            raise IndependentWorkerRunError("independent_worker_run_identity_invalid")
        if (row.get("workflow_id") != workflow_id
                or row.get("path") != _WORKFLOW_PATH
                or row.get("event") != "workflow_dispatch"
                or row.get("status") != "completed"
                or row.get("conclusion") not in {"success", "failure"}
                or row.get("head_sha") != expected_sha
                or row.get("head_branch") != expected_branch
                or not isinstance(repository_row, dict)
                or repository_row.get("full_name") != repository
                or not isinstance(head_repository, dict)
                or head_repository.get("full_name") != repository):
            raise IndependentWorkerRunError("independent_worker_run_metadata_mismatch")
        if task_id not in expected_tasks or task_id in seen_tasks:
            raise IndependentWorkerRunError("independent_worker_task_binding_invalid")
        seen_ids.add(run_id)
        seen_tasks.add(task_id)
        normalized.append({
            "task_id": task_id,
            "run_id": run_id,
            "run_attempt": attempt,
            "workflow_id": workflow_id,
            "workflow_path": _WORKFLOW_PATH,
            "repository": repository,
            "event": "workflow_dispatch",
            "head_sha": expected_sha,
            "head_branch": expected_branch,
            "status": "completed",
            "conclusion": row["conclusion"],
        })

    if seen_tasks != set(expected_tasks) or len(seen_ids) != 3:
        raise IndependentWorkerRunError("independent_worker_task_run_set_incomplete")
    return sorted(normalized, key=lambda item: item["task_id"])
