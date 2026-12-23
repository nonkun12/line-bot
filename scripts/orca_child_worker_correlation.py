"""Resolve exactly three independently dispatched child workflow runs.

The workflow_dispatch API does not return a run ID. The parent therefore lists
runs and correlates them by an unpredictable dispatch nonce carried in the
child run-name, then validates each run's immutable Actions metadata.
"""
from __future__ import annotations

import re
from typing import Any

from scripts.orca_child_worker_run import (
    ChildWorkerRunError, validate_child_worker_run,
)


class ChildWorkerCorrelationError(ValueError):
    """Child workflow dispatches cannot be mapped unambiguously to task slots."""


_NONCE = re.compile(r"[0-9a-f]{32}")
_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def resolve_three_child_runs(
    runs: Any, *, correlation_id: str, expected_tasks: dict[str, str],
    repository: str, repository_id: int, expected_sha: str, expected_ref: str,
    parent_run_id: str,
) -> dict[str, dict[str, Any]]:
    """Resolve one successful child run for each task, rejecting ambiguity.

    expected_tasks maps task ID to the exact 64-hex lease ID held by the parent.
    Child run display_title must equal the canonical title containing the nonce
    and task ID. Child-provided artifact contents never establish this mapping.
    """
    if not isinstance(correlation_id, str) or not _NONCE.fullmatch(correlation_id):
        raise ChildWorkerCorrelationError("child_correlation_nonce_invalid")
    if not isinstance(expected_tasks, dict) or len(expected_tasks) != 3:
        raise ChildWorkerCorrelationError("child_expected_task_set_invalid")
    for task_id, lease_id in expected_tasks.items():
        if (not isinstance(task_id, str) or not _TASK.fullmatch(task_id)
                or not isinstance(lease_id, str)
                or not re.fullmatch(r"[0-9a-f]{64}", lease_id)):
            raise ChildWorkerCorrelationError("child_expected_task_binding_invalid")
    if not isinstance(runs, list):
        raise ChildWorkerCorrelationError("child_runs_list_invalid")

    matches: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in expected_tasks}
    for run in runs:
        if not isinstance(run, dict):
            continue
        title = run.get("display_title")
        if not isinstance(title, str):
            continue
        for task_id in expected_tasks:
            expected_title = f"Orca independent worker [{correlation_id}] task={task_id}"
            if title == expected_title:
                matches[task_id].append(run)

    if any(len(rows) != 1 for rows in matches.values()):
        raise ChildWorkerCorrelationError("child_run_missing_or_ambiguous")
    selected: dict[str, dict[str, Any]] = {}
    run_ids: list[str] = []
    for task_id, rows in matches.items():
        try:
            proof = validate_child_worker_run(
                rows[0], repository=repository, repository_id=repository_id,
                expected_sha=expected_sha, expected_ref=expected_ref,
                parent_run_id=parent_run_id, expected_task_id=task_id,
                expected_lease_id=expected_tasks[task_id],
            )
        except ChildWorkerRunError as exc:
            raise ChildWorkerCorrelationError(str(exc)) from None
        selected[task_id] = proof
        run_ids.append(proof["run_id"])
    if len(set(run_ids)) != 3:
        raise ChildWorkerCorrelationError("child_run_id_reused")
    return selected
