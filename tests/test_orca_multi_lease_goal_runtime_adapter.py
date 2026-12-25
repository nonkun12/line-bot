from __future__ import annotations

import pytest

from scripts.orca_multi_lease_goal_runtime_adapter import (
    MultiLeaseAdapterError,
    validate_environment,
    validate_budget_attestation_runtime,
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
        "LOCAL_MODEL_PROVIDER": "litert-lm",
        "RSI_LOCAL_TASK_MODEL_NAME": "gemma4-e2b",
        "MAX_TASKS": "3",
        "AUTO_APPLY_PATCH": "false",
        "AUTO_DEPLOY": "false",
        "CONTROL_TOWER_KILL_SWITCH": "false",
    }


def test_three_worker_environment_accepts_only_complete_safe_attestations():
    validate_environment(valid_env())

def test_worker_budget_attestation_must_match_gemma4_runtime_profile():
    from scripts.orca_budget_attestation import build_attestation

    env = valid_env()
    env["RSI_LOCAL_MODEL_BASE_URL"] = "http://127.0.0.1:9379/v1"
    evidence = build_attestation(
        repository="nonkun12/line-bot",
        repository_private=False,
        runner_label="ubuntu-24.04",
        owner_confirmed="false",
        run_id="700001",
        run_attempt="1",
        base_sha="a" * 40,
        provider="litert-lm",
        model="gemma4-e2b",
        endpoint=env["RSI_LOCAL_MODEL_BASE_URL"],
        inference_verified="true",
    )
    validate_budget_attestation_runtime(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt="1", base_sha="a" * 40, env=env,
    )


def test_other_approved_local_model_attestation_cannot_authorize_gemma4_worker():
    from scripts.orca_budget_attestation import build_attestation

    env = valid_env()
    env["RSI_LOCAL_MODEL_BASE_URL"] = "http://127.0.0.1:9379/v1"
    evidence = build_attestation(
        repository="nonkun12/line-bot",
        repository_private=False,
        runner_label="ubuntu-24.04",
        owner_confirmed="false",
        run_id="700001",
        run_attempt="1",
        base_sha="a" * 40,
        provider="ollama",
        model="lfm3:1.7b-qad-q4_0",
        endpoint="http://127.0.0.1:11434",
        inference_verified="true",
    )
    with pytest.raises(MultiLeaseAdapterError, match="budget_attestation_model_runtime_mismatch"):
        validate_budget_attestation_runtime(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt="1", base_sha="a" * 40, env=env,
        )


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
    ("LOCAL_MODEL_PROVIDER", "gemini", "local_model_provider_not_litert_lm"),
    ("RSI_LOCAL_TASK_MODEL_NAME", "gemma4:12b", "required_gemma4_e2b_model_not_verified"),
    ("MAX_TASKS", "1", "three_worker_dispatch_requires_max_tasks_3"),
])
def test_non_gemma4_or_non_three_worker_configuration_is_rejected(key, value, reason):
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



def test_receipt_evidence_binds_source_run_and_authoritative_queue_snapshot():
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    receipt = {
        "task_id": "task-1", "lease_id": "lease-1", "status": "failed",
        "source_run_id": "700001", "source_run_attempt": 2,
        "base_sha": "a" * 40, "evidence_sha256": "b" * 64,
        "recovery_ai_hold": {"decision": "HOLD", "retry_authorized": False},
    }
    evidence = build_receipt_evidence(
        repository="nonkun12/line-bot", run_id="700001", run_attempt=2,
        base_sha="a" * 40, queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json", queue_ref_sha="c" * 40,
        queue_revision=19, receipts=[receipt],
        source_workflow=".github/workflows/orca-three-worker-goal-runtime.yml",
    )
    assert evidence["source"]["run_id"] == "700001"
    assert evidence["source"]["run_attempt"] == 2
    assert evidence["source"]["workflow"] == ".github/workflows/orca-three-worker-goal-runtime.yml"
    assert evidence["queue"] == {
        "branch": "orca-state", "path": "state/multi-lease-queue.json",
        "ref_sha": "c" * 40, "revision": 19,
    }
    assert evidence["results"] == [receipt]
    assert evidence["execution_authorized"] is False
    assert evidence["retry_authorized"] is False
    assert evidence["hold_clear_authorized"] is False
    assert "tasks" not in evidence and "approvals" not in evidence


@pytest.mark.parametrize("override", [
    {"run_id": "0"}, {"run_attempt": 0}, {"base_sha": "bad"},
    {"queue_ref_sha": "bad"}, {"queue_revision": True}, {"receipts": ["not-a-receipt"]},
])
def test_receipt_evidence_rejects_invalid_provenance(override):
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    values = {
        "repository": "nonkun12/line-bot", "run_id": "700001",
        "run_attempt": 2, "base_sha": "a" * 40,
        "queue_branch": "orca-state", "queue_path": "state/multi-lease-queue.json",
        "queue_ref_sha": "c" * 40, "queue_revision": 19, "receipts": [],
    }
    values.update(override)
    with pytest.raises(MultiLeaseAdapterError, match="multi_lease_receipt_evidence_invalid"):
        build_receipt_evidence(**values)



def test_receipt_evidence_excludes_receipts_from_other_source_runs():
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    current = {
        "task_id": "task-current", "lease_id": "lease-current",
        "status": "completed", "source_run_id": "700001",
        "source_run_attempt": 2, "base_sha": "a" * 40,
    }
    historical = {
        "task_id": "task-old", "lease_id": "lease-old",
        "status": "failed", "source_run_id": "699999",
        "source_run_attempt": 1, "base_sha": "b" * 40,
    }
    evidence = build_receipt_evidence(
        repository="nonkun12/line-bot", run_id="700001", run_attempt=2,
        base_sha="a" * 40, queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json", queue_ref_sha="c" * 40,
        queue_revision=20, receipts=[historical, current],
    )
    assert evidence["results"] == [current]


def test_receipt_evidence_rejects_current_run_receipt_with_wrong_base_sha():
    from scripts.orca_multi_lease_goal_runtime_adapter import (
        MultiLeaseAdapterError, build_receipt_evidence,
    )

    receipt = {
        "task_id": "task-current", "lease_id": "lease-current",
        "status": "failed", "source_run_id": "700001",
        "source_run_attempt": 2, "base_sha": "b" * 40,
    }
    with pytest.raises(MultiLeaseAdapterError, match="multi_lease_receipt_provenance_mismatch"):
        build_receipt_evidence(
            repository="nonkun12/line-bot", run_id="700001", run_attempt=2,
            base_sha="a" * 40, queue_branch="orca-state",
            queue_path="state/multi-lease-queue.json", queue_ref_sha="c" * 40,
            queue_revision=20, receipts=[receipt],
        )


@pytest.mark.parametrize("statuses", [
    ["FAILED", "FAILED", "FAILED"],
    ["REVIEW_PENDING", "FAILED", "REVIEW_PENDING"],
    ["QUARANTINED", "REVIEW_PENDING", "REVIEW_PENDING"],
    ["REVIEW_PENDING", "REVIEW_PENDING", "UNKNOWN"],
])
def test_worker_results_exit_nonzero_for_failed_or_unknown_worker_outcomes(statuses):
    from scripts.orca_multi_lease_goal_runtime_adapter import worker_results_exit_code

    result = {"claimed": 3, "workers": {
        f"task-{index}": {"status": status, "lease_id": f"lease-{index}"}
        for index, status in enumerate(statuses, start=1)
    }}
    assert worker_results_exit_code(result) == 81


@pytest.mark.parametrize("status", [
    "REVIEW_PENDING", "PATCH_PENDING_REA", "PROVISIONAL_PENDING_REA",
])
def test_worker_results_exit_zero_only_for_explicit_rea_handoff_states(status):
    from scripts.orca_multi_lease_goal_runtime_adapter import worker_results_exit_code

    result = {"claimed": 3, "workers": {
        f"task-{index}": {"status": status, "lease_id": f"lease-{index}"}
        for index in range(1, 4)
    }}
    assert worker_results_exit_code(result) == 0


@pytest.mark.parametrize("result", [
    {},
    {"workers": {}},
    {"workers": {"task-1": {"status": "REVIEW_PENDING"}}},
    {"claimed": 3, "workers": {
        "task-1": {"status": "REVIEW_PENDING", "lease_id": "lease-1"},
        "task-2": {"status": "REVIEW_PENDING", "lease_id": "lease-2"},
        "task-3": None,
    }},
    {"claimed": 2, "workers": {
        f"task-{index}": {"status": "REVIEW_PENDING", "lease_id": f"lease-{index}"}
        for index in range(1, 4)
    }},
    {"claimed": 3, "workers": {
        f"task-{index}": {"status": "REVIEW_PENDING"}
        for index in range(1, 4)
    }},
])
def test_worker_results_exit_nonzero_for_missing_or_malformed_worker_rows(result):
    from scripts.orca_multi_lease_goal_runtime_adapter import worker_results_exit_code

    assert worker_results_exit_code(result) == 81
