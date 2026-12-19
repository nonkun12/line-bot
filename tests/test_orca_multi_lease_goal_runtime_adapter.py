from __future__ import annotations

import pytest

from scripts.orca_multi_lease_goal_runtime_adapter import (
    MultiLeaseAdapterError,
    validate_environment,
    build_completion_attestation_verifier,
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


def test_completion_verifier_requires_real_attestor_and_replay_guard_configuration():
    with pytest.raises(MultiLeaseAdapterError, match="trusted_attestor_identity_missing"):
        build_completion_attestation_verifier({})


def test_completion_verifier_is_constructed_from_pinned_attestor_and_durable_guard(tmp_path):
    env = valid_env() | {
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "ORCA_ATTESTOR_WORKFLOW_PATH": ".github/workflows/trusted-receipt-supervisor.yml",
        "ORCA_ATTESTOR_WORKFLOW_SHA": "a" * 40,
        "ORCA_ATTESTOR_RUN_ID": "12345",
        "ORCA_ATTESTOR_RUN_ATTEMPT": "1",
        "ORCA_REPLAY_GUARD_TOKEN": "test-token",
        "ORCA_REPLAY_GUARD_ANCHOR_SHA": "b" * 40,
        "ORCA_SUPERVISOR_ENVELOPE_DIR": str(tmp_path),
    }
    verifier = build_completion_attestation_verifier(env)
    assert callable(verifier)
