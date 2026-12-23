from __future__ import annotations

import copy

import pytest

from scripts.orca_child_worker_run import ChildWorkerRunError, validate_child_worker_run


PARENT = "51000000000"
SHA = "a" * 40
LEASE = "b" * 64


def valid_run():
    return {
        "id": 51000000001,
        "run_attempt": 1,
        "repository": {"full_name": "nonkun12/line-bot", "id": 1287811740},
        "path": ".github/workflows/orca-independent-worker.yml",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "success",
    }


def validate(run):
    return validate_child_worker_run(
        run, repository_id=1287811740, expected_sha=SHA,
        expected_ref="refs/heads/main", parent_run_id=PARENT,
        expected_task_id="task-a", expected_lease_id=LEASE,
    )


def test_accepts_only_exact_successful_independent_child_run():
    proof = validate(valid_run())
    assert proof["run_id"] == "51000000001"
    assert proof["task_id"] == "task-a"
    assert proof["lease_id"] == LEASE


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("id", 51000000000, "child_run_is_parent"),
    ("id", "51000000001:1", "child_run_id_invalid"),
    ("repository", {"full_name": "attacker/repo", "id": 1287811740}, "child_run_repository_mismatch"),
    ("repository", {"full_name": "nonkun12/line-bot", "id": 1}, "child_run_repository_id_mismatch"),
    ("path", ".github/workflows/other.yml", "child_run_workflow_mismatch"),
    ("event", "push", "child_run_event_mismatch"),
    ("head_branch", "feature", "child_run_branch_mismatch"),
    ("head_sha", "f" * 40, "child_run_sha_mismatch"),
    ("status", "in_progress", "child_run_not_successful"),
    ("conclusion", "failure", "child_run_not_successful"),
    ("run_attempt", 0, "child_run_attempt_invalid"),
])
def test_rejects_forged_or_incomplete_child_run_metadata(field, value, reason):
    run = copy.deepcopy(valid_run())
    run[field] = value
    with pytest.raises(ChildWorkerRunError, match=reason):
        validate(run)


def test_rejects_invalid_task_or_lease_binding():
    with pytest.raises(ChildWorkerRunError, match="child_run_task_binding_invalid"):
        validate_child_worker_run(
            valid_run(), repository_id=1287811740, expected_sha=SHA,
            expected_ref="refs/heads/main", parent_run_id=PARENT,
            expected_task_id="", expected_lease_id=LEASE,
        )
    with pytest.raises(ChildWorkerRunError, match="child_run_lease_binding_invalid"):
        validate_child_worker_run(
            valid_run(), repository_id=1287811740, expected_sha=SHA,
            expected_ref="refs/heads/main", parent_run_id=PARENT,
            expected_task_id="task-a", expected_lease_id="not-a-lease",
        )
