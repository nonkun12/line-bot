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


def test_one_worker_canary_environment_accepts_complete_safe_attestations():
    env = valid_env()
    env["MAX_TASKS"] = "1"
    validate_environment(env)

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
    ("MAX_TASKS", "2", "worker_dispatch_requires_max_tasks_1_or_3"),
])
def test_non_gemma4_or_invalid_worker_count_configuration_is_rejected(key, value, reason):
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
    marker = "- name: Admit exact owner-approved task or consult local Gemma 4 E2B"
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


def test_one_worker_receipt_evidence_binds_exactly_one_requested_task():
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    receipt = {
        "task_id": "task-one", "lease_id": "lease-one", "status": "completed",
        "source_run_id": "700002", "source_run_attempt": 1,
        "base_sha": "a" * 40,
    }
    evidence = build_receipt_evidence(
        repository="nonkun12/line-bot", run_id="700002", run_attempt=1,
        base_sha="a" * 40, queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json", queue_ref_sha="c" * 40,
        queue_revision=21, receipts=[receipt],
        source_workflow=".github/workflows/orca-one-worker-canary.yml",
        expected_task_ids=["task-one"],
    )
    assert evidence["results"] == [receipt]
    assert evidence["execution_authorized"] is False
    assert evidence["patch_authorized"] is False
    assert evidence["merge_deploy_authorized"] is False


@pytest.mark.parametrize(
    ("worker_status", "expected_exit"),
    [("REVIEW_PENDING", 0), ("FAILED", 81), ("QUARANTINED", 81),
     ("PATCH_PENDING_REA", 81), ("PROVISIONAL_PENDING_REA", 81)],
)
def test_adapter_main_returns_nonzero_unless_every_worker_is_review_pending(
    monkeypatch, tmp_path, worker_status, expected_exit,
):
    import json
    import scripts.orca_multi_lease_goal_runtime_adapter as adapter

    monkeypatch.setenv("MAX_TASKS", "1")
    monkeypatch.setenv("ORCA_MULTI_LEASE_RESULTS_PATH", str(tmp_path / "results.json"))
    monkeypatch.setattr(adapter, "run_three_workers", lambda: {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": 1,
        "workers": {"task-one": {"status": worker_status}},
    })

    assert adapter.main() == expected_exit
    saved = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert saved["workers"]["task-one"]["status"] == worker_status


def test_adapter_main_rejects_missing_worker_result(monkeypatch, tmp_path):
    import scripts.orca_multi_lease_goal_runtime_adapter as adapter

    monkeypatch.setenv("MAX_TASKS", "1")
    monkeypatch.setenv("ORCA_MULTI_LEASE_RESULTS_PATH", str(tmp_path / "results.json"))
    monkeypatch.setattr(adapter, "run_three_workers", lambda: {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": 1,
        "workers": {},
    })

    assert adapter.main() == 81


def test_one_worker_signing_secret_is_not_exposed_to_non_main_dispatch_refs():
    from pathlib import Path

    workflow = Path(".github/workflows/orca-one-worker-canary.yml").read_text(encoding="utf-8")
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'" in workflow
    assert "refs/heads/fix/canary-bwrap-apparmor-profile')" not in workflow


def test_three_worker_workflow_does_not_depend_on_one_worker_canary_and_keeps_sandbox():
    from pathlib import Path

    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(encoding="utf-8")
    assert "Require a real successful one-worker canary on this exact main SHA" not in workflow
    assert "single_worker_success_proof_missing_for_exact_main_sha" not in workflow
    assert "One-worker canary is diagnostic only" in workflow
    assert "actions: read" in workflow
    assert "apparmor-profiles apparmor-utils iproute2" in workflow
    assert "ip link set lo up" in workflow


def test_receipt_evidence_accepts_exact_worker_results_waiting_for_independent_rea():
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence

    task_ids = ["task-one", "task-two", "task-three"]
    outcomes = {
        "task-one": {
            "status": "PATCH_PENDING_REA", "lease_id": "lease-one",
            "produced_sha": "a" * 40, "patch_sha256": "b" * 64,
            "changed_paths": ["src/one.py"], "rea_verification_required": True,
        },
        "task-two": {
            "status": "PROVISIONAL_PENDING_REA", "lease_id": "lease-two",
            "produced_sha": "c" * 40, "run_nonce": "d" * 32,
            "patch_sha256": "e" * 64, "changed_paths": ["src/two.py"],
            "rea_verification_required": True,
        },
        "task-three": {
            "status": "REVIEW_PENDING", "lease_id": "lease-three",
            "result_status": "NO_CHANGE", "produced_sha": "f" * 40,
        },
    }
    receipt = {
        "task_id": "task-three", "lease_id": "lease-three", "status": "completed",
        "source_run_id": "700003", "source_run_attempt": 1,
        "base_sha": "1" * 40,
    }
    evidence = build_receipt_evidence(
        repository="nonkun12/line-bot", run_id="700003", run_attempt=1,
        base_sha="1" * 40, queue_branch="orca-state",
        queue_path="state/multi-lease-queue.json", queue_ref_sha="2" * 40,
        queue_revision=22, receipts=[receipt], expected_task_ids=task_ids,
        worker_outcomes=outcomes,
    )
    assert set(evidence["worker_outcomes"]) == set(task_ids)
    assert evidence["worker_outcomes"]["task-one"]["status"] == "PATCH_PENDING_REA"
    assert evidence["worker_outcomes"]["task-two"]["rea_verification_required"] is True
    assert "patch_base64" not in str(evidence["worker_outcomes"])
    assert evidence["execution_authorized"] is False
    assert evidence["patch_authorized"] is False
    assert evidence["merge_deploy_authorized"] is False


def test_receipt_evidence_rejects_incomplete_or_unknown_worker_outcomes():
    from scripts.orca_multi_lease_goal_runtime_adapter import (
        MultiLeaseAdapterError, build_receipt_evidence,
    )

    base = {
        "repository": "nonkun12/line-bot", "run_id": "700004",
        "run_attempt": 1, "base_sha": "1" * 40,
        "queue_branch": "orca-state", "queue_path": "state/multi-lease-queue.json",
        "queue_ref_sha": "2" * 40, "queue_revision": 23, "receipts": [],
        "expected_task_ids": ["task-one"],
    }
    with pytest.raises(MultiLeaseAdapterError, match="multi_lease_worker_outcomes_incomplete"):
        build_receipt_evidence(**base, worker_outcomes={})
    with pytest.raises(MultiLeaseAdapterError, match="multi_lease_worker_outcome_status_invalid"):
        build_receipt_evidence(**base, worker_outcomes={
            "task-one": {"status": "DONE", "lease_id": "lease-one"},
        })


def test_adapter_error_preserves_whether_workers_had_started():
    from scripts.orca_multi_lease_goal_runtime_adapter import MultiLeaseAdapterError

    assert MultiLeaseAdapterError("attestation_failed").workers_started is False
    assert MultiLeaseAdapterError("attestation_failed", workers_started=True).workers_started is True
