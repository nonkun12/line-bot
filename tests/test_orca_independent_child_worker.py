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
    "AUTONOMOUS_TEST_ADMISSION_POLICY": "true",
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


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        import json
        return json.dumps(self.payload).encode()


def _parent_payload(**updates):
    value = {
        "id": 600, "path": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "event": "workflow_dispatch", "head_branch": "main",
        "head_sha": "a" * 40, "status": "in_progress",
    }
    value.update(updates)
    return value


def _parent_env():
    return {
        "ORCA_PARENT_RUN_ID": "600",
        "ORCA_CORRELATION_ID": "b" * 32,
        "ORCA_WORKER_SLOT": "2",
    }


def test_child_requires_active_exact_parent_workflow_run():
    from scripts.orca_independent_child_worker import _validate_parent_run

    _validate_parent_run(
        _parent_env(), repository="nonkun12/line-bot", token="test-token",
        child_sha="a" * 40, opener=lambda *_args, **_kwargs: _Response(_parent_payload()),
    )


@pytest.mark.parametrize("updates", [
    {"id": 601},
    {"path": ".github/workflows/other.yml"},
    {"event": "push"},
    {"head_branch": "feature"},
    {"head_sha": "c" * 40},
    {"status": "completed"},
])
def test_child_rejects_parent_run_identity_mismatch(updates):
    from scripts.orca_independent_child_worker import _validate_parent_run

    with pytest.raises(ChildWorkerAdapterError, match="child_parent_run_binding_mismatch"):
        _validate_parent_run(
            _parent_env(), repository="nonkun12/line-bot", token="test-token",
            child_sha="a" * 40,
            opener=lambda *_args, **_kwargs: _Response(_parent_payload(**updates)),
        )


def test_child_rejects_invalid_parent_nonce_before_api_call():
    from scripts.orca_independent_child_worker import _validate_parent_run

    env = _parent_env()
    env["ORCA_CORRELATION_ID"] = "bad"
    with pytest.raises(ChildWorkerAdapterError, match="child_parent_dispatch_binding_invalid"):
        _validate_parent_run(
            env, repository="nonkun12/line-bot", token="test-token",
            child_sha="a" * 40, opener=lambda *_args, **_kwargs: pytest.fail("API must not be called"),
        )


def _child_run(run_id: int, slot: str, *, status="in_progress", conclusion=None):
    return {
        "id": run_id, "run_attempt": 1,
        "repository": {"full_name": "nonkun12/line-bot", "id": 12345},
        "path": ".github/workflows/orca-independent-worker.yml",
        "event": "workflow_dispatch", "head_branch": "main",
        "head_sha": "a" * 40, "status": status, "conclusion": conclusion,
        "display_title": f"Orca independent worker [{'b' * 32}] slot={slot}",
    }


def test_child_claim_barrier_requires_three_distinct_real_child_runs():
    from scripts.orca_independent_child_worker import _validate_three_child_barrier

    env = _parent_env() | {"GITHUB_REPOSITORY_ID": "12345"}
    result = _validate_three_child_barrier(
        [_child_run(701, "1"), _child_run(702, "2"), _child_run(703, "3")],
        env=env, repository="nonkun12/line-bot", child_sha="a" * 40,
    )
    assert {slot: row["run_id"] for slot, row in result.items()} == {
        "1": "701", "2": "702", "3": "703",
    }


def test_child_claim_barrier_rejects_partial_or_duplicate_dispatch():
    from scripts.orca_independent_child_worker import _validate_three_child_barrier

    env = _parent_env() | {"GITHUB_REPOSITORY_ID": "12345"}
    with pytest.raises(ChildWorkerAdapterError, match="barrier_not_satisfied"):
        _validate_three_child_barrier(
            [_child_run(701, "1"), _child_run(702, "2")],
            env=env, repository="nonkun12/line-bot", child_sha="a" * 40,
        )
    with pytest.raises(ChildWorkerAdapterError, match="barrier_not_satisfied"):
        _validate_three_child_barrier(
            [_child_run(701, "1"), _child_run(702, "1"), _child_run(703, "3")],
            env=env, repository="nonkun12/line-bot", child_sha="a" * 40,
        )


def test_child_claim_barrier_rejects_failed_sibling_before_any_claim():
    from scripts.orca_independent_child_worker import _validate_three_child_barrier

    env = _parent_env() | {"GITHUB_REPOSITORY_ID": "12345"}
    rows = [_child_run(701, "1"), _child_run(702, "2"),
            _child_run(703, "3", status="completed", conclusion="failure")]
    with pytest.raises(ChildWorkerAdapterError, match="barrier_not_satisfied"):
        _validate_three_child_barrier(
            rows, env=env, repository="nonkun12/line-bot", child_sha="a" * 40,
        )


def _claimed_child_queue():
    from scripts.orca_multi_lease_queue import claim_batch, new_state

    tasks = []
    for index in range(3):
        task_id = f"child-task-{index}"
        tasks.append({
            "task_id": task_id, "status": "queued", "base_sha": "a" * 40,
            "allowed_paths": ["tests/"], "instruction_sha256": "b" * 64,
            "attempts": 0, "max_attempts": 2, "active_lease_id": None,
            "approval": {"task_id": task_id, "base_sha": "a" * 40},
        })
    state = new_state(tasks=tasks)
    workers = [
        {"owner": "github-actions:orca-independent-worker", "run_id": str(8000 + i)}
        for i in range(3)
    ]
    claimed, leases = claim_batch(
        state, expected_revision=0, workers=workers,
        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
        max_claims=3, lease_seconds=2400, require_three_worker_ids=True,
    )

    class Store:
        def load(self):
            return "1" * 40, claimed

    return Store(), workers, leases, claimed


def test_child_waits_for_parent_atomic_lease_for_its_exact_run_id():
    from scripts.orca_independent_child_worker import _wait_for_preclaimed_lease

    store, workers, leases, _ = _claimed_child_queue()
    lease = _wait_for_preclaimed_lease(
        store, run_id=workers[1]["run_id"], expected_base_sha="a" * 40,
        timeout_seconds=1, sleep=lambda _seconds: None,
    )
    assert lease == leases[1]
    assert lease["owner"] == workers[1]["owner"]


def test_child_never_uses_another_run_or_expired_batch_lease():
    from scripts.orca_independent_child_worker import _wait_for_preclaimed_lease

    store, _, _, _ = _claimed_child_queue()
    with pytest.raises(ChildWorkerAdapterError, match="atomic_child_lease_timeout"):
        _wait_for_preclaimed_lease(
            store, run_id="99999999999", expected_base_sha="a" * 40,
            timeout_seconds=0, sleep=lambda _seconds: None,
        )
