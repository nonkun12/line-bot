from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import orca_goal_runtime_adapter as adapter


def _safe_environment(tmp_path: Path, *, policy: str = "false") -> dict[str, str]:
    attestation = tmp_path / "budget-attestation.json"
    attestation.write_text("{}", encoding="utf-8")
    return {
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED": "true",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY": "true",
        "AUTONOMOUS_TEST_ADMISSION_POLICY": policy,
        "ORCA_GLOBAL_HOLD_CLEAR": "true",
        "ORCA_BUDGET_EVIDENCE_VERIFIED": "true",
        "ORCA_BUDGET_ATTESTATION_PATH": str(attestation),
        "AUTO_APPLY_PATCH": "false",
        "AUTO_DEPLOY": "false",
        "CONTROL_TOWER_KILL_SWITCH": "false",
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "GITHUB_RUN_ID": "12345",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "a" * 40,
    }


def test_existing_catalog_approved_task_does_not_require_candidate_policy_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _safe_environment(tmp_path, policy="false")
    monkeypatch.setattr(adapter, "_validate_budget_attestation", lambda values: None)

    adapter.validate_execution_environment(env)


def test_existing_catalog_approved_task_still_requires_sandbox_and_global_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _safe_environment(tmp_path, policy="false")
    monkeypatch.setattr(adapter, "_validate_budget_attestation", lambda values: None)

    for key in ("AUTONOMOUS_LOOP_EXECUTION_ENABLED",
                "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
                "ORCA_GLOBAL_HOLD_CLEAR",
                "ORCA_BUDGET_EVIDENCE_VERIFIED"):
        blocked = dict(env)
        blocked[key] = "false"
        with pytest.raises(adapter.GoalRuntimeAdapterError, match="execution_gate_missing"):
            adapter.validate_execution_environment(blocked)


def test_worker_still_requires_exact_execution_approved_catalog_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _safe_environment(tmp_path, policy="false")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(adapter, "_validate_budget_attestation", lambda values: None)

    task_id = "review-coverage-gap-b355e388aa"
    instruction = "append one bounded regression test"
    allowed_paths = ["tests/test_english_core_image_auto_batch.py"]
    catalog_path = tmp_path / "catalog.json"
    approval = {"approval_id": "signed-approval-placeholder", "task_id": task_id}
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": allowed_paths,
        "execution_approved": True,
        "recovery_parent_task_id": "parent-test-task",
    }]}), encoding="utf-8")

    def runner(args):
        queued = json.loads(args.task_queue.read_text(encoding="utf-8"))["tasks"][0]
        assert queued["approval"] == approval
        assert queued["recovery_parent_task_id"] == "parent-test-task"
        args.results.write_text(
            json.dumps({"task_id": task_id, "status": "NO_CHANGE"}) + "\n",
            encoding="utf-8",
        )
        return 0

    worker = adapter.GoalRuntimeWorker(
        catalog_path=catalog_path,
        state_path=tmp_path / "state.json",
        stop_file=tmp_path / "stop",
        goal_state_output=tmp_path / "goal.json",
        results_path=tmp_path / "results.jsonl",
        runner=runner,
        current_sha=lambda: "a" * 40,
        root=tmp_path,
    )
    result = worker.run_claimed_task(
        task={"task_id": task_id, "base_sha": "a" * 40, "orca_lease": {"lease_id": "lease-1"},
              "approval": approval, "recovery_parent_task_id": "parent-test-task"},
        instruction=instruction,
        allowed_paths=allowed_paths,
    )

    assert result["task_id"] == task_id
    assert result["result"]["status"] == "NO_CHANGE"


def test_worker_rejects_catalog_entry_without_execution_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _safe_environment(tmp_path, policy="false")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(adapter, "_validate_budget_attestation", lambda values: None)

    task_id = "review-coverage-gap-b355e388aa"
    instruction = "append one bounded regression test"
    allowed_paths = ["tests/test_english_core_image_auto_batch.py"]
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": allowed_paths,
        "execution_approved": False,
    }]}), encoding="utf-8")
    worker = adapter.GoalRuntimeWorker(
        catalog_path=catalog_path,
        state_path=tmp_path / "state.json",
        stop_file=tmp_path / "stop",
        goal_state_output=tmp_path / "goal.json",
        results_path=tmp_path / "results.jsonl",
        runner=lambda args: 0,
        current_sha=lambda: "a" * 40,
        root=tmp_path,
    )

    with pytest.raises(adapter.GoalRuntimeAdapterError, match="runtime_catalog_admission_mismatch"):
        worker.run_claimed_task(
            task={"task_id": task_id, "base_sha": "a" * 40, "orca_lease": {"lease_id": "lease-1"}},
            instruction=instruction,
            allowed_paths=allowed_paths,
        )



def test_pre_execution_diagnostic_is_sanitized_and_bound_to_run(tmp_path: Path):
    path = tmp_path / "diagnostic.json"
    result = adapter.write_pre_execution_diagnostic(
        reason_code="orca_goal_runtime_adapter_failed",
        exception_class="PermissionError",
        output_path=path,
        env={"GITHUB_RUN_ID": "12345", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40},
    )
    record = json.loads(result.read_text(encoding="utf-8"))
    assert record["source_run_id"] == "12345"
    assert record["source_run_attempt"] == 2
    assert record["source_sha"] == "a" * 40
    assert record["reason_code"] == "orca_goal_runtime_adapter_failed"
    assert record["exception_class"] == "PermissionError"
    assert record["status"] == "BLOCKED"
    assert record["execution_authorized"] is False
    assert record["patch_authorized"] is False
    assert record["hold_clear_authorized"] is False
    assert record["merge_deploy_authorized"] is False


def test_pre_execution_diagnostic_rejects_missing_source_identity(tmp_path: Path):
    with pytest.raises(ValueError, match="pre_execution_source_identity_invalid"):
        adapter.write_pre_execution_diagnostic(
            reason_code="orca_goal_runtime_adapter_failed",
            exception_class="RuntimeError",
            output_path=tmp_path / "diagnostic.json",
            env={"GITHUB_RUN_ID": "", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40},
        )



def test_empty_signed_orca_queue_is_classified_as_not_run():
    from scripts.orca_goal_runtime_adapter import classify_adapter_exception
    from scripts.orca_queue_engine import QueueTransitionError

    assert classify_adapter_exception(QueueTransitionError("queue_empty")) == (
        "signed_orca_queue_empty", "NOT_RUN", 78,
    )


def test_other_queue_transition_errors_remain_fail_closed():
    from scripts.orca_goal_runtime_adapter import classify_adapter_exception
    from scripts.orca_queue_engine import QueueTransitionError

    assert classify_adapter_exception(QueueTransitionError("claim_task_validator_invalid")) == (
        "claim_task_validator_invalid", "BLOCKED", 80,
    )
    assert classify_adapter_exception(QueueTransitionError("queue_has_nonclaimable_tasks")) == (
        "queue_has_nonclaimable_tasks", "BLOCKED", 80,
    )



def test_goal_runtime_adapter_error_reason_is_sanitized():
    from scripts.orca_goal_runtime_adapter import GoalRuntimeAdapterError, classify_adapter_exception

    assert classify_adapter_exception(GoalRuntimeAdapterError("runtime_catalog_invalid")) == (
        "runtime_catalog_invalid", "BLOCKED", 80,
    )
    assert classify_adapter_exception(GoalRuntimeAdapterError("secret\nvalue")) == (
        "orca_goal_runtime_adapter_failed", "BLOCKED", 80,
    )


def test_unknown_exception_is_fail_closed_without_message_leakage():
    from scripts.orca_goal_runtime_adapter import classify_adapter_exception

    assert classify_adapter_exception(RuntimeError("token=do-not-leak")) == (
        "orca_goal_runtime_adapter_failed", "BLOCKED", 80,
    )



def test_worker_preserves_nonzero_exit_diagnostics_without_authorizing_followup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = _safe_environment(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(adapter, "_validate_budget_attestation", lambda values: None)

    task_id = "diagnostic-task"
    instruction = "run bounded test"
    allowed_paths = ["tests/"]
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id, "instruction": instruction,
        "allowed_paths": allowed_paths, "execution_approved": True,
    }]}), encoding="utf-8")
    goal_state = tmp_path / "goal-state.json"

    def runner(args):
        args.runtime_diagnostic_output.write_text(json.dumps({
            "stdout_tail": "runtime stdout: stage=planner",
            "stderr_tail": "runtime stderr: model invocation failed",
        }), encoding="utf-8")
        goal_state.write_text(json.dumps({"tasks": [{
            "task_id": task_id, "status": "HELD",
            "hold_reason": "guarded_runtime_or_evidence_gate_failed",
            "failure_evidence": {
                "stage": "child_runner", "reason_code": "runner_nonzero_exit",
                "child_exit_code": 1, "result_status": "BLOCKED",
            },
        }]}), encoding="utf-8")
        return 17

    worker = adapter.GoalRuntimeWorker(
        catalog_path=catalog_path, state_path=tmp_path / "state.json",
        stop_file=tmp_path / "stop", goal_state_output=goal_state,
        results_path=tmp_path / "results.jsonl", runner=runner,
        current_sha=lambda: "a" * 40, root=tmp_path,
    )
    with pytest.raises(adapter.GoalRuntimeAdapterError, match="goal_runtime_exit_not_success") as caught:
        worker.run_claimed_task(
            task={"task_id": task_id, "base_sha": "a" * 40,
                  "orca_lease": {"lease_id": "lease-1"}},
            instruction=instruction, allowed_paths=allowed_paths,
        )

    diagnostic = caught.value.diagnostic
    assert diagnostic["stage"] == "goal_runtime_nonzero_exit"
    assert diagnostic["exit_code"] == 17
    assert "stage=planner" in diagnostic["stdout_tail"]
    assert "model invocation failed" in diagnostic["stderr_tail"]
    assert diagnostic["goal_state_file_exists"] is True
    assert diagnostic["goal_state_task_diagnostic"] == {
        "task_id": task_id,
        "status": "HELD",
        "hold_reason": "guarded_runtime_or_evidence_gate_failed",
        "failure_evidence": {
            "stage": "child_runner",
            "reason_code": "runner_nonzero_exit",
            "result_status": "BLOCKED",
            "child_exit_code": 1,
        },
    }
    assert diagnostic["results_file_exists"] is False
    assert "execution_authorized" not in diagnostic
