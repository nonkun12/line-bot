"""Adversarial tests for independent GitHub Actions worker run identity."""
from __future__ import annotations

import copy

import pytest

from scripts.orca_independent_worker_runs import (
    IndependentWorkerRunError,
    validate_three_child_runs,
)

SHA = "a" * 40
TASKS = ["task-a", "task-b", "task-c"]
REPOSITORY = "nonkun12/line-bot"
WORKFLOW_ID = 123456


def _run(index: int, task: str) -> dict:
    return {
        "id": 9000000000 + index,
        "run_attempt": 1,
        "workflow_id": WORKFLOW_ID,
        "path": ".github/workflows/orca-independent-worker.yml",
        "event": "workflow_dispatch",
        "display_title": "ASDI Worker: " + task,
        "status": "completed",
        "conclusion": "success",
        "head_sha": SHA,
        "head_branch": "main",
        "repository": {"full_name": REPOSITORY},
        "head_repository": {"full_name": REPOSITORY},
    }


def _valid_runs():
    return [_run(index, task) for index, task in enumerate(TASKS, 1)]


def _validate(rows):
    return validate_three_child_runs(
        rows, repository=REPOSITORY, workflow_id=WORKFLOW_ID,
        expected_sha=SHA, expected_branch="main", task_ids=TASKS,
    )


def test_accepts_three_distinct_real_api_run_ids_and_returns_task_binding():
    result = _validate(_valid_runs())
    assert len(result) == 3
    assert len({row["run_id"] for row in result}) == 3
    assert {row["task_id"] for row in result} == set(TASKS)
    assert all(row["run_attempt"] == 1 for row in result)


@pytest.mark.parametrize("mutator", [
    lambda rows: rows[0].update(id="9000000000:1"),
    lambda rows: rows[1].update(id=rows[0]["id"]),
    lambda rows: rows[2].update(run_attempt=0),
    lambda rows: rows[0].update(workflow_id=WORKFLOW_ID + 1),
    lambda rows: rows[0].update(path=".github/workflows/other.yml"),
    lambda rows: rows[0].update(event="push"),
    lambda rows: rows[0].update(status="in_progress"),
    lambda rows: rows[0].update(conclusion="cancelled"),
    lambda rows: rows[0].update(head_sha="b" * 40),
    lambda rows: rows[0].update(head_branch="feature"),
    lambda rows: rows[0].update(repository={"full_name": "attacker/fork"}),
    lambda rows: rows[0].update(head_repository={"full_name": "attacker/fork"}),
    lambda rows: rows[0].update(display_title="ASDI Worker: task-not-in-batch"),
    lambda rows: rows[1].update(display_title="ASDI Worker: task-a"),
])
def test_rejects_forged_or_mismatched_child_run_metadata(mutator):
    rows = copy.deepcopy(_valid_runs())
    mutator(rows)
    with pytest.raises(IndependentWorkerRunError):
        _validate(rows)


def test_rejects_missing_or_extra_runs():
    with pytest.raises(IndependentWorkerRunError, match="run_count"):
        _validate(_valid_runs()[:2])
    with pytest.raises(IndependentWorkerRunError, match="run_count"):
        _validate(_valid_runs() + [_run(4, "task-d")])


def test_rejects_duplicate_expected_task_ids():
    with pytest.raises(IndependentWorkerRunError, match="expected_identity"):
        validate_three_child_runs(
            _valid_runs(), repository=REPOSITORY, workflow_id=WORKFLOW_ID,
            expected_sha=SHA, expected_branch="main", task_ids=["task-a", "task-a", "task-c"],
        )


def test_accepts_completed_failed_child_as_a_real_execution_record():
    rows = _valid_runs()
    rows[1]["conclusion"] = "failure"
    result = _validate(rows)
    assert next(row for row in result if row["task_id"] == "task-b")["conclusion"] == "failure"
