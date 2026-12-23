from __future__ import annotations

import pytest

from scripts.orca_independent_child_worker import (
    ChildWorkerAdapterError, _validate_env,
)


BASE = {
    "ORCA_MULTI_LEASE_ENABLED": "true",
    "ORCA_WORKER_ENABLED": "true",
    "AUTONOMOUS_LOOP_EXECUTION_ENABLED": "true",
    "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY": "true",
    "ORCA_GLOBAL_HOLD_CLEAR": "true",
    "ORCA_BUDGET_EVIDENCE_VERIFIED": "true",
    "FREE_ONLY_BILLING_GUARD_CONFIRMED": "true",
    "LOCAL_MODEL_INFERENCE_VERIFIED": "true",
    "AUTO_APPLY_PATCH": "false",
    "AUTO_DEPLOY": "false",
    "CONTROL_TOWER_KILL_SWITCH": "false",
    "LOCAL_MODEL_PROVIDER": "litert-lm",
    "RSI_LOCAL_TASK_MODEL_NAME": "gemma4-e2b",
    "RSI_LOCAL_MODEL_NAME": "gemma4-e2b",
    "RSI_LOCAL_MODEL_PROTOCOL": "openai-compatible",
    "RSI_LOCAL_MODEL_BASE_URL": "http://127.0.0.1:9379/v1",
    "MAX_TASKS": "1",
}


def test_child_adapter_accepts_only_exact_one_worker_gates():
    _validate_env(BASE)


@pytest.mark.parametrize("key,value,reason", [
    ("ORCA_MULTI_LEASE_ENABLED", "false", "execution_gate_missing"),
    ("FREE_ONLY_BILLING_GUARD_CONFIRMED", "false", "execution_gate_missing"),
    ("LOCAL_MODEL_INFERENCE_VERIFIED", "false", "execution_gate_missing"),
    ("AUTO_APPLY_PATCH", "true", "execution_safety_flag_enabled"),
    ("AUTO_DEPLOY", "true", "execution_safety_flag_enabled"),
    ("CONTROL_TOWER_KILL_SWITCH", "true", "execution_safety_flag_enabled"),
    ("LOCAL_MODEL_PROVIDER", "ollama", "local_model_provider_not_litert_lm"),
    ("RSI_LOCAL_TASK_MODEL_NAME", "other", "required_gemma4_e2b_model_not_verified"),
    ("RSI_LOCAL_MODEL_BASE_URL", "http://remote/v1", "local_model_endpoint_not_litert_loopback"),
    ("MAX_TASKS", "3", "child_worker_requires_max_tasks_1"),
])
def test_child_adapter_fails_closed_on_gate_mismatch(key, value, reason):
    env = dict(BASE)
    env[key] = value
    with pytest.raises(ChildWorkerAdapterError, match=reason):
        _validate_env(env)
