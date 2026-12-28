from __future__ import annotations

import copy
import hashlib
from datetime import datetime, timezone

import pytest

from scripts.orca_multi_lease_queue import claim_batch, new_state
from scripts.orca_multi_lease_rea_finalizer import (
    MultiLeaseREAFinalizationError,
    finalize_three_workers,
)


class MemoryStore:
    def __init__(self, state):
        self.state = copy.deepcopy(state)
        self.ref = "a" * 40

    def load(self):
        return self.ref, copy.deepcopy(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        if expected_ref_sha != self.ref:
            from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict
            raise MultiLeaseStateConflict("conflict")
        self.state = copy.deepcopy(new_state)
        self.ref = hashlib.sha1((self.ref + str(self.state["revision"])).encode()).hexdigest()
        return self.ref


def _fixture():
    now = datetime.now(timezone.utc)
    tasks = []
    for index in range(1, 4):
        tasks.append({
            "task_id": f"task-{index}",
            "status": "queued",
            "attempts": 0,
            "max_attempts": 2,
            "approval": {"task_id": f"task-{index}", "base_sha": "b" * 40},
            "base_sha": "b" * 40,
            "allowed_paths": [f"tests/worker_{index}.py"],
            "instruction_sha256": "c" * 64,
        })
    state = new_state(tasks=tasks)
    claimed, leases = claim_batch(
        state,
        expected_revision=0,
        workers=[
            {"owner": f"owner-{i}", "run_id": f"run-{i}", "source_run_id": "515000", "source_run_attempt": 1}
            for i in range(1, 4)
        ],
        approval_verifier=lambda approval, task: True,
        task_validator=lambda task: True,
        max_claims=3,
        now=now,
    )
    store = MemoryStore(claimed)
    worker_results, rea_results = {}, {}
    for index, lease in enumerate(leases, 1):
        task_id = lease["task_id"]
        worker_results[task_id] = {
            "status": "PROVISIONAL_PENDING_REA",
            "lease_id": lease["lease_id"],
            "produced_sha": f"{index:040x}",
            "patch_sha256": f"{index:064x}",
        }
        rea_results[task_id] = {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": f"{index + 10:040x}",
            "candidate_branch": f"rea-candidate/12345/{task_id}",
            "verification_run_id": 20000 + index,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
            "recovery_ai_resume_authorized": False,
        }
    return store, worker_results, rea_results


def test_finalize_three_exact_rea_results_to_review_pending_only():
    store, workers, rea = _fixture()
    result = finalize_three_workers(store=store, worker_results=workers, rea_results=rea)

    assert result["status"] == "THREE_WORKERS_VERIFIED_PENDING_REVIEW"
    assert result["task_ids"] == ["task-1", "task-2", "task-3"]
    assert all(task["status"] == "review_pending" for task in store.state["tasks"])
    assert store.state["leases"] == {}
    assert [row["status"] for row in store.state["results"]] == ["completed"] * 3
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_missing_one_rea_result_blocks_before_any_lease_transition():
    store, workers, rea = _fixture()
    del rea["task-3"]
    before = copy.deepcopy(store.state)

    with pytest.raises(MultiLeaseREAFinalizationError, match="exact_three_matching_results_required"):
        finalize_three_workers(store=store, worker_results=workers, rea_results=rea)

    assert store.state == before


def test_non_false_authority_flag_blocks_before_any_lease_transition():
    store, workers, rea = _fixture()
    rea["task-2"]["merge_deploy_authorized"] = True
    before = copy.deepcopy(store.state)

    with pytest.raises(MultiLeaseREAFinalizationError, match="rea_authority_flag_not_false"):
        finalize_three_workers(store=store, worker_results=workers, rea_results=rea)

    assert store.state == before


def test_repeat_finalization_is_idempotent():
    store, workers, rea = _fixture()
    first = finalize_three_workers(store=store, worker_results=workers, rea_results=rea)
    revision = store.state["revision"]
    second = finalize_three_workers(store=store, worker_results=workers, rea_results=rea)

    assert second == first
    assert store.state["revision"] == revision
