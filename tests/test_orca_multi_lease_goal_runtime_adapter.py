from __future__ import annotations

import pytest

from scripts.orca_multi_lease_goal_runtime_adapter import (
    MultiLeaseAdapterError,
    validate_environment,
    validate_queued_tasks_not_held,
)


def valid_env():
    return {
        "ORCA_MULTI_LEASE_ENABLED": "true",
        "ORCA_WORKER_ENABLED": "true",
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED": "true",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY": "true",
        "AUTONOMOUS_TEST_ADMISSION_POLICY": "true",
        "ORCA_GLOBAL_HOLD_CLEAR": "true",
        "ORCA_BUDGET_EVIDENCE_VERIFIED": "true",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED": "true",
        "LOCAL_MODEL_INFERENCE_VERIFIED": "true",
        "LOCAL_MODEL_PROVIDER": "ollama",
        "RSI_LOCAL_TASK_MODEL_NAME": "lfm3:1.7b-qad-q4_0",
        "MAX_TASKS": "3",
        "AUTO_APPLY_PATCH": "false",
        "AUTO_DEPLOY": "false",
        "CONTROL_TOWER_KILL_SWITCH": "false",
    }


def test_three_worker_environment_accepts_only_complete_safe_attestations():
    validate_environment(valid_env())


@pytest.mark.parametrize("key", [
    "ORCA_MULTI_LEASE_ENABLED",
    "ORCA_WORKER_ENABLED",
    "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
    "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
    "AUTONOMOUS_TEST_ADMISSION_POLICY",
    "ORCA_GLOBAL_HOLD_CLEAR",
    "ORCA_BUDGET_EVIDENCE_VERIFIED",
    "FREE_ONLY_BILLING_GUARD_CONFIRMED",
    "LOCAL_MODEL_INFERENCE_VERIFIED",
])
def test_missing_required_gate_fails_closed(key):
    env = valid_env()
    env[key] = "false"
    with pytest.raises(MultiLeaseAdapterError, match="execution_gate_missing"):
        validate_environment(env)


@pytest.mark.parametrize(("key", "value"), [
    ("AUTO_APPLY_PATCH", "true"),
    ("AUTO_DEPLOY", "true"),
    ("CONTROL_TOWER_KILL_SWITCH", "true"),
])
def test_unsafe_runtime_switch_fails_closed(key, value):
    env = valid_env()
    env[key] = value
    with pytest.raises(MultiLeaseAdapterError, match="execution_safety_flag_enabled"):
        validate_environment(env)


@pytest.mark.parametrize(("key", "value", "reason"), [
    ("LOCAL_MODEL_PROVIDER", "gemini", "local_model_provider_not_ollama"),
    ("RSI_LOCAL_TASK_MODEL_NAME", "gemma4:12b", "required_local_lfm3_model_not_verified"),
    ("MAX_TASKS", "1", "three_worker_dispatch_requires_max_tasks_3"),
])
def test_non_lfm3_or_non_three_worker_configuration_is_rejected(key, value, reason):
    env = valid_env()
    env[key] = value
    with pytest.raises(MultiLeaseAdapterError, match=reason):
        validate_environment(env)



def test_durable_recovery_hold_blocks_queued_task_reclaim():
    queue_state = {"tasks": [{"task_id": "held-task", "status": "queued"}]}
    durable_state = {
        "recovery_ai": {
            "schema_version": 1,
            "tasks": {"held-task": {"held": True}},
            "checkpoint": None,
        }
    }
    with pytest.raises(MultiLeaseAdapterError, match="recovery_ai_hold_blocks_queued_task"):
        validate_queued_tasks_not_held(queue_state, durable_state)


def test_durable_recovery_hold_gate_requires_valid_durable_state():
    queue_state = {"tasks": [{"task_id": "task-a", "status": "queued"}]}
    with pytest.raises(MultiLeaseAdapterError, match="durable_recovery_ai_state_missing_or_invalid"):
        validate_queued_tasks_not_held(queue_state, {})


def test_non_held_queued_tasks_pass_recovery_hold_gate():
    queue_state = {"tasks": [{"task_id": "task-a", "status": "queued"}]}
    durable_state = {
        "recovery_ai": {
            "schema_version": 1,
            "tasks": {"task-a": {"held": False}},
            "checkpoint": None,
        }
    }
    validate_queued_tasks_not_held(queue_state, durable_state)
