from __future__ import annotations

import pytest

from scripts.orca_dispatch_independent_workers import (
    ChildDispatchError, _candidate_runs, dispatch_and_wait,
)


def test_candidate_matching_requires_exact_nonce_and_slot_title():
    rows = [
        {"id": 10, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=1"},
        {"id": 11, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=2"},
        {"id": 12, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=3"},
        {"id": 13, "display_title": "Orca independent worker [" + "b" * 32 + "] slot=1"},
        {"id": 14, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=4"},
    ]
    result = _candidate_runs(rows, "a" * 32)
    assert [result[slot][0]["id"] for slot in ("1", "2", "3")] == [10, 11, 12]


def test_candidate_matching_rejects_non_list_input_as_empty():
    assert _candidate_runs({}, "a" * 32) == {"1": [], "2": [], "3": []}


def test_dispatch_requires_explicit_parent_authorization_and_main_identity():
    with pytest.raises(ChildDispatchError, match="identity_or_approval_invalid"):
        dispatch_and_wait(env={
            "GITHUB_REPOSITORY": "nonkun12/line-bot",
            "GITHUB_TOKEN": "token",
            "GITHUB_RUN_ID": "100",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": "a" * 40,
            "GITHUB_REF": "refs/heads/main",
            "CONFIRM_THREE_WORKER_EXECUTION": "false",
        }, opener=lambda *_args, **_kwargs: pytest.fail("API must not be called"))


@pytest.mark.parametrize("field,value", [
    ("GITHUB_REPOSITORY", "fork/line-bot"),
    ("GITHUB_RUN_ID", "100:1"),
    ("GITHUB_RUN_ATTEMPT", "0"),
    ("GITHUB_SHA", "short"),
    ("GITHUB_REF", "refs/heads/feature"),
])
def test_dispatch_rejects_invalid_parent_identity(field, value):
    env = {
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "GITHUB_TOKEN": "token",
        "GITHUB_RUN_ID": "100",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REF": "refs/heads/main",
        "CONFIRM_THREE_WORKER_EXECUTION": "true",
    }
    env[field] = value
    with pytest.raises(ChildDispatchError, match="identity_or_approval_invalid"):
        dispatch_and_wait(env=env, opener=lambda *_args, **_kwargs: pytest.fail("API must not be called"))


def _claim_env(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text('{"tasks":[]}', encoding="utf-8")
    return {
        "ORCA_STATE_BRANCH": "orca-state",
        "ORCA_MULTI_LEASE_STATE_PATH": "state/multi-lease-queue.json",
        "AUTONOMOUS_LOOP_TASK_CATALOG": str(catalog),
        "ORCA_APPROVAL_PUBLIC_KEYS_JSON": '{"key":"public"}',
        "ORCA_MULTI_LEASE_ENABLED": "true",
        "ORCA_WORKER_ENABLED": "true",
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED": "true",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY": "true",
        "AUTONOMOUS_TEST_ADMISSION_POLICY": "true",
        "ORCA_GLOBAL_HOLD_CLEAR": "true",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED": "true",
        "ORCA_RUNNER_BILLING_GUARD_VERIFIED": "true",
        "CONFIRM_THREE_WORKER_EXECUTION": "true",
        "AUTO_APPLY_PATCH": "false",
        "AUTO_DEPLOY": "false",
        "CONTROL_TOWER_KILL_SWITCH": "false",
    }


def _claim_state(count=3):
    from scripts.orca_multi_lease_queue import new_state

    tasks = []
    for index in range(count):
        task_id = f"atomic-task-{index}"
        tasks.append({
            "task_id": task_id, "status": "queued", "base_sha": "a" * 40,
            "allowed_paths": ["tests/"], "instruction_sha256": "b" * 64,
            "attempts": 0, "max_attempts": 2, "active_lease_id": None,
            "approval": {"task_id": task_id, "base_sha": "a" * 40},
        })
    return new_state(tasks=tasks)


def test_parent_claims_all_three_real_child_runs_in_one_cas_commit(tmp_path, monkeypatch):
    from scripts.orca_dispatch_independent_workers import _claim_three_child_tasks
    import scripts.orca_approval_verifier as approval_module
    import scripts.orca_github_multi_lease_store as store_module
    import scripts.orca_state_branch_guard as guard_module
    import scripts.orca_worker_bridge as bridge_module

    class FakeStore:
        instance = None
        def __init__(self, **_kwargs):
            self.ref = "1" * 40
            self.state = _claim_state(3)
            self.commits = 0
            FakeStore.instance = self
        def load(self):
            return self.ref, self.state
        def commit(self, *, expected_ref_sha, new_state):
            assert expected_ref_sha == self.ref
            self.state = new_state
            self.ref = "2" * 40
            self.commits += 1

    monkeypatch.setattr(store_module, "GitHubMultiLeaseStateStore", FakeStore)
    monkeypatch.setattr(guard_module, "require_protected_branch", lambda **_kwargs: None)
    monkeypatch.setattr(approval_module, "build_ed25519_verifier", lambda _keys: lambda *_args: True)
    monkeypatch.setattr(bridge_module, "resolve_claimed_instruction", lambda *_args, **_kwargs: ("instruction", ["tests/"]))
    proof = {
        slot: {"run_id": str(9000 + index)}
        for index, slot in enumerate(("1", "2", "3"), start=1)
    }
    leases = _claim_three_child_tasks(
        proof, env=_claim_env(tmp_path), repository="nonkun12/line-bot",
        token="token", expected_sha="a" * 40,
    )
    store = FakeStore.instance
    assert store.commits == 1
    assert set(leases) == {"1", "2", "3"}
    assert {lease["run_id"] for lease in leases.values()} == {"9001", "9002", "9003"}
    assert len(store.state["leases"]) == 3
    assert all(task["status"] == "leased" for task in store.state["tasks"])


def test_parent_does_not_commit_a_partial_two_task_claim(tmp_path, monkeypatch):
    from scripts.orca_dispatch_independent_workers import (
        ChildDispatchError, _claim_three_child_tasks,
    )
    import scripts.orca_approval_verifier as approval_module
    import scripts.orca_github_multi_lease_store as store_module
    import scripts.orca_state_branch_guard as guard_module
    import scripts.orca_worker_bridge as bridge_module

    class FakeStore:
        instance = None
        def __init__(self, **_kwargs):
            self.ref = "1" * 40
            self.state = _claim_state(2)
            self.commits = 0
            FakeStore.instance = self
        def load(self):
            return self.ref, self.state
        def commit(self, *, expected_ref_sha, new_state):
            self.commits += 1
            self.state = new_state
            self.ref = "2" * 40

    monkeypatch.setattr(store_module, "GitHubMultiLeaseStateStore", FakeStore)
    monkeypatch.setattr(guard_module, "require_protected_branch", lambda **_kwargs: None)
    monkeypatch.setattr(approval_module, "build_ed25519_verifier", lambda _keys: lambda *_args: True)
    monkeypatch.setattr(bridge_module, "resolve_claimed_instruction", lambda *_args, **_kwargs: ("instruction", ["tests/"]))
    proof = {slot: {"run_id": str(9100 + index)} for index, slot in enumerate(("1", "2", "3"), start=1)}
    with pytest.raises(ChildDispatchError, match="atomic_three_task_claim_unavailable"):
        _claim_three_child_tasks(
            proof, env=_claim_env(tmp_path), repository="nonkun12/line-bot",
            token="token", expected_sha="a" * 40,
        )
    assert FakeStore.instance.commits == 0
