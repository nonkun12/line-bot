from __future__ import annotations

import pytest

from scripts.orca_multi_lease_goal_runtime_adapter import (
    MultiLeaseAdapterError,
    validate_environment,
)


def valid_env():
    return {
        "ORCA_MULTI_LEASE_ENABLED": "true",
        "ORCA_WORKER_ENABLED": "true",
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED": "true",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY": "true",
        "ORCA_GLOBAL_HOLD_CLEAR": "true",
        "ORCA_BUDGET_EVIDENCE_VERIFIED": "true",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED": "true",
        "LOCAL_MODEL_INFERENCE_VERIFIED": "true",
        "LOCAL_MODEL_PROVIDER": "litert-local",
        "RSI_LOCAL_TASK_MODEL_NAME": "gemma4-e2b-32k",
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
    ("LOCAL_MODEL_PROVIDER", "openai", "local_model_provider_not_litert_local"),
    ("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0", "required_local_gemma4_e2b_model_not_verified"),
    ("MAX_TASKS", "1", "three_worker_dispatch_requires_max_tasks_3"),
])
def test_non_gemma4_e2b_or_non_three_worker_configuration_is_rejected(key, value, reason):
    env = valid_env()
    env[key] = value
    with pytest.raises(MultiLeaseAdapterError, match=reason):
        validate_environment(env)


def test_three_worker_path_is_independent_of_single_task_test_policy_admission():
    env = valid_env()
    env["AUTONOMOUS_TEST_ADMISSION_POLICY"] = "false"
    validate_environment(env)


def test_owner_three_worker_comment_selects_signed_multi_lease_path():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert "github.event.comment.author_association == 'OWNER'" in workflow
    assert "github.event.comment.body == '/distributed-loop max_tasks=3'" in workflow
    marker = "- name: Local Gemma 4 E2B decides bounded task admission"
    start = workflow.index(marker)
    end = workflow.index("- name: Run one bounded autonomous task", start)
    assert "env.ENABLE_THREE_WORKER_TRIAL != 'true'" in workflow[start:end]
