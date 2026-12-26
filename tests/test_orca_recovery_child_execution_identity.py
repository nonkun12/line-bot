import json

import pytest

from core import line_development_runtime as development_runtime
from scripts import autonomous_worker_sandbox, run_minimal_autonomous_loop


PARENT_TARGETS = {
    "task-refill-read-json-test-20261102": "tests/test_autonomous_task_refill.py",
    "proposal-generator-unknown-goal-status-exclusion-regression-20261125": (
        "tests/test_autonomous_task_proposals.py"
    ),
    "queue-progress-rejects-whitespace-only-task-id-20261204": (
        "tests/test_distributed_loop_queue_progress.py"
    ),
}


@pytest.mark.parametrize(("parent_id", "target"), PARENT_TARGETS.items())
def test_signed_recovery_child_uses_parent_only_for_deterministic_policy(
    monkeypatch, parent_id, target
):
    run_id = "51759591999"
    run_attempt = "1"
    child_id = f"{parent_id}-r{run_id}a{run_attempt}"
    monkeypatch.setenv("ORCA_RECOVERY_CHILD_ADMISSION", "true")
    monkeypatch.setenv("AUTONOMOUS_RECOVERY_PARENT_TASK_ID", parent_id)
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", run_attempt)

    execution_id = development_runtime._autonomous_execution_task_id(child_id)
    policy_task_id = development_runtime._autonomous_task_id_for_state(
        type("State", (), {"autonomous_task_id": child_id, "chosen": target})()
    )

    assert execution_id == parent_id
    assert policy_task_id == parent_id
    assert development_runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[policy_task_id] == target
    assert development_runtime._is_provider_free_autonomous_task(execution_id) is True
    assert run_minimal_autonomous_loop._deterministic_target_for_task(
        {"id": child_id, "recovery_parent_task_id": parent_id, "allowed_paths": [target]}
    ) == target


def test_recovery_child_parent_binding_rejects_mismatched_run_identity(monkeypatch):
    monkeypatch.setenv("ORCA_RECOVERY_CHILD_ADMISSION", "true")
    monkeypatch.setenv("AUTONOMOUS_RECOVERY_PARENT_TASK_ID", next(iter(PARENT_TARGETS)))
    monkeypatch.setenv("GITHUB_RUN_ID", "51759591999")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")

    with pytest.raises(ValueError, match="recovery_child_execution_identity_invalid"):
        development_runtime._autonomous_execution_task_id("different-child-r51759591999a1")


def test_parent_identity_without_recovery_admission_fails_closed(monkeypatch):
    monkeypatch.delenv("ORCA_RECOVERY_CHILD_ADMISSION", raising=False)
    monkeypatch.setenv("AUTONOMOUS_RECOVERY_PARENT_TASK_ID", next(iter(PARENT_TARGETS)))
    monkeypatch.setenv("GITHUB_RUN_ID", "51759591999")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")

    with pytest.raises(ValueError, match="recovery_child_execution_identity_invalid"):
        development_runtime._autonomous_execution_task_id(
            f"{next(iter(PARENT_TARGETS))}-r51759591999a1"
        )


def test_load_tasks_preserves_only_validated_recovery_parent_identity(tmp_path, monkeypatch):
    parent_id = next(iter(PARENT_TARGETS))
    child_id = f"{parent_id}-r51759591999a1"
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({
            "tasks": [{
                "id": child_id,
                "instruction": "bounded test-only task",
                "allowed_paths": [PARENT_TARGETS[parent_id]],
                "recovery_parent_task_id": parent_id,
            }]
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(run_minimal_autonomous_loop, "QUEUE", queue)

    assert run_minimal_autonomous_loop.load_tasks() == [{
        "id": child_id,
        "instruction": "bounded test-only task",
        "allowed_paths": [PARENT_TARGETS[parent_id]],
        "recovery_parent_task_id": parent_id,
    }]


def test_registry_preflight_binds_recovery_parent_to_signed_catalog_identity():
    parent_id = next(iter(PARENT_TARGETS))
    child_id = f"{parent_id}-r51759591999a1"
    task = {
        "id": child_id,
        "instruction": "bounded test-only task",
        "allowed_paths": [PARENT_TARGETS[parent_id]],
        "recovery_parent_task_id": parent_id,
    }
    registered = [{**task, "execution_approved": True}]

    assert run_minimal_autonomous_loop.registry_preflight([task], registered)["status"] == "PASS"

    forged = {**task, "recovery_parent_task_id": "other-parent"}
    result = run_minimal_autonomous_loop.registry_preflight([forged], registered)
    assert result["status"] == "BLOCKED"
    assert result["rejected_tasks"][0]["reason"] == "recovery_parent_identity_mismatch"


def test_recovery_parent_identity_is_explicitly_allowlisted_inside_sandbox():
    assert "AUTONOMOUS_RECOVERY_PARENT_TASK_ID" in autonomous_worker_sandbox.WORKER_ENV_ALLOWLIST
    assert "ORCA_RECOVERY_CHILD_ADMISSION" in autonomous_worker_sandbox.WORKER_ENV_ALLOWLIST

@pytest.mark.parametrize("parent_id", sorted(PARENT_TARGETS))
def test_recovery_child_inherits_parent_hold_identity(parent_id):
    child = {
        "id": f"{parent_id}-r51759591999a1",
        "recovery_parent_task_id": parent_id,
    }
    assert run_minimal_autonomous_loop.recovery_identity_for_catalog_task(child) == parent_id


def test_non_recovery_task_uses_its_own_recovery_identity():
    task = {"id": "ordinary-task"}
    assert run_minimal_autonomous_loop.recovery_identity_for_catalog_task(task) == "ordinary-task"


def test_invalid_recovery_parent_identity_fails_closed():
    with pytest.raises(ValueError, match="recovery parent identity invalid"):
        run_minimal_autonomous_loop.recovery_identity_for_catalog_task({
            "id": "child-task", "recovery_parent_task_id": "../untrusted"
        })

@pytest.mark.parametrize(("parent_id", "target"), PARENT_TARGETS.items())
def test_recovery_child_manager_uses_parent_deterministic_target(monkeypatch, parent_id, target):
    run_id = "51759591999"
    run_attempt = "1"
    child_id = f"{parent_id}-r{run_id}a{run_attempt}"
    monkeypatch.setenv("ORCA_RECOVERY_CHILD_ADMISSION", "true")
    monkeypatch.setenv("AUTONOMOUS_RECOVERY_PARENT_TASK_ID", parent_id)
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", run_attempt)
    monkeypatch.setattr(development_runtime.worker, "repo_files", lambda: [target])

    def forbidden_model_selection(*args, **kwargs):
        raise AssertionError("admitted Recovery child must use its parent's deterministic target")

    monkeypatch.setattr(development_runtime.worker, "choose_file", forbidden_model_selection)
    state = development_runtime.DevelopmentState(
        client=None, instruction="signed Recovery child deterministic task",
        autonomous_task_id=child_id,
    )
    result = development_runtime.DevelopmentExecutor(state).execute(
        development_runtime.AgentTask(
            "manager", development_runtime.AgentRole.MANAGER,
            "Select one safe implementation target.",
            resources=frozenset({"target-selection"}),
        )
    )

    assert result.success is True
    assert result.summary == f"selected {target}"
    assert state.autonomous_task_id == child_id

