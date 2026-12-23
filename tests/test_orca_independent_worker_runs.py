"""Adversarial tests for independent GitHub Actions worker run identity."""
from __future__ import annotations

import copy

import pytest

from scripts.orca_independent_worker_runs import (
    IndependentWorkerRunError, validate_three_child_runs,
)

SHA = "a" * 40
TASKS = ["task-a", "task-b", "task-c"]
REPOSITORY = "nonkun12/line-bot"
WORKFLOW_ID = 123456
NONCE = "b" * 32
PARENT_RUN_ID = "8000000000"
TASK_RUN_IDS = {task: str(9000000000 + i) for i, task in enumerate(TASKS, 1)}
SLOTS = {task: str(i) for i, task in enumerate(TASKS, 1)}


def _run(task: str) -> dict:
    slot = SLOTS[task]
    return {
        "id": int(TASK_RUN_IDS[task]),
        "run_attempt": 1,
        "workflow_id": WORKFLOW_ID,
        "path": ".github/workflows/orca-independent-worker.yml",
        "event": "workflow_dispatch",
        "display_title": f"Orca independent worker [{NONCE}] slot={slot}",
        "status": "completed",
        "conclusion": "success",
        "head_sha": SHA,
        "head_branch": "main",
        "repository": {"full_name": REPOSITORY},
        "head_repository": {"full_name": REPOSITORY},
    }


def _valid_runs():
    return [_run(task) for task in TASKS]


def _validate(rows):
    return validate_three_child_runs(
        rows, repository=REPOSITORY, workflow_id=WORKFLOW_ID,
        expected_sha=SHA, expected_branch="main", task_run_ids=TASK_RUN_IDS,
        task_run_attempts={task: 1 for task in TASKS}, worker_slots=SLOTS, correlation_id=NONCE, parent_run_id=PARENT_RUN_ID,
    )


def test_accepts_three_distinct_real_api_run_ids_and_task_slot_binding():
    result = _validate(_valid_runs())
    assert len(result) == 3
    assert {row["task_id"]: row["run_id"] for row in result} == TASK_RUN_IDS
    assert {row["task_id"]: row["slot"] for row in result} == SLOTS
    assert all(row["run_attempt"] == 1 for row in result)


@pytest.mark.parametrize("mutator", [
    lambda rows: rows[0].update(id="9000000000:1"),
    lambda rows: rows[1].update(id=rows[0]["id"]),
    lambda rows: rows[2].update(run_attempt=0),
    lambda rows: rows[0].update(workflow_id=WORKFLOW_ID + 1),
    lambda rows: rows[0].update(path=".github/workflows/other.yml"),
    lambda rows: rows[0].update(event="push"),
    lambda rows: rows[0].update(status="in_progress"),
    lambda rows: rows[0].update(conclusion="failure"),
    lambda rows: rows[0].update(head_sha="b" * 40),
    lambda rows: rows[0].update(head_branch="feature"),
    lambda rows: rows[0].update(repository={"full_name": "attacker/fork"}),
    lambda rows: rows[0].update(head_repository={"full_name": "attacker/fork"}),
    lambda rows: rows[0].update(display_title=f"Orca independent worker [{NONCE}] slot=3"),
])
def test_rejects_forged_or_mismatched_child_run_metadata(mutator):
    rows = copy.deepcopy(_valid_runs())
    mutator(rows)
    with pytest.raises(IndependentWorkerRunError):
        _validate(rows)


def test_rejects_missing_or_extra_runs():
    with pytest.raises(IndependentWorkerRunError, match="run_count"):
        _validate(_valid_runs()[:2])
    extra = _valid_runs() + [_run("task-a")]
    with pytest.raises(IndependentWorkerRunError, match="run_count"):
        _validate(extra)


def test_rejects_parent_or_substituted_run_identity():
    rows = _valid_runs()
    rows[0]["id"] = int(PARENT_RUN_ID)
    with pytest.raises(IndependentWorkerRunError, match="run_identity_invalid"):
        _validate(rows)
    with pytest.raises(IndependentWorkerRunError, match="manifest_run_ids_mismatch"):
        validate_three_child_runs(
            _valid_runs(), repository=REPOSITORY, workflow_id=WORKFLOW_ID,
            expected_sha=SHA, expected_branch="main",
            task_run_ids={**TASK_RUN_IDS, "task-a": "9999999999"},
            task_run_attempts={task: 1 for task in TASKS}, worker_slots=SLOTS, correlation_id=NONCE, parent_run_id=PARENT_RUN_ID,
        )


def test_rejects_duplicate_expected_task_ids_and_slot_mapping():
    with pytest.raises(IndependentWorkerRunError, match="expected_identity"):
        validate_three_child_runs(
            _valid_runs(), repository=REPOSITORY, workflow_id=WORKFLOW_ID,
            expected_sha=SHA, expected_branch="main",
            task_run_ids={"task-a": "1", "task-b": "2", "task-c": "3"},
            task_run_attempts={task: 1 for task in TASKS},
            worker_slots={"task-a": "1", "task-b": "1", "task-c": "3"},
            correlation_id=NONCE, parent_run_id=PARENT_RUN_ID,
        )
