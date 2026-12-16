from datetime import datetime, timezone
from threading import Barrier, Lock

import pytest

from scripts.orca_multi_lease_queue import new_state, validate_state
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict
from scripts.orca_multi_lease_runtime import run_parallel, MultiLeaseRuntimeError

BASE = "a" * 40
INSTRUCTION = "Improve isolated unit test coverage"
TASK_IDS = ["task-a", "task-b", "task-c"]


def make_task(task_id):
    import hashlib
    return {
        "task_id": task_id, "status": "queued", "base_sha": BASE,
        "attempts": 0, "max_attempts": 2, "active_lease_id": None,
        "allowed_paths": ["tests/"], "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "approval": {"task_id": task_id, "base_sha": BASE},
    }


class MemoryStore:
    def __init__(self):
        self.ref = "1" * 40
        self.state = new_state(tasks=[make_task(x) for x in TASK_IDS])
        self.lock = Lock()
    def load(self):
        with self.lock:
            return self.ref, self.state
    def commit(self, *, expected_ref_sha, new_state):
        with self.lock:
            if expected_ref_sha != self.ref:
                raise MultiLeaseStateConflict("multi_lease_ref_changed")
            validate_state(new_state)
            assert new_state["revision"] == self.state["revision"] + 1
            self.state = new_state
            self.ref = format(int(self.ref, 16) + 1, "040x")
            return self.ref
    def snapshot(self):
        return self.load()[1]


class Worker:
    def __init__(self, task, barrier, fail=False):
        self.task, self.barrier, self.fail = task, barrier, fail
    def run_claimed_task(self, *, task, instruction, allowed_paths):
        assert task["task_id"] == self.task["task_id"]
        assert instruction == INSTRUCTION and allowed_paths == ["tests/"]
        self.barrier.wait(timeout=5)
        if self.fail:
            raise RuntimeError("injected_worker_failure")
        return {"task_id": task["task_id"], "result": {"ok": True}}


def workers():
    return [{"owner": f"worker-{i}", "run_id": f"run-{i}"} for i in range(3)]


def test_three_workers_claim_and_execute_concurrently_with_independent_results():
    store = MemoryStore()
    barrier = Barrier(3)
    created = []
    def factory(task, lease, instruction, paths):
        created.append((task["task_id"], lease["lease_id"], tuple(paths)))
        return Worker(task, barrier)
    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda task, receipt: {
            "status": "PASS", "produced_sha": BASE,
        },
    )
    assert result["claimed"] == 3
    assert len(created) == 3
    assert len({row[1] for row in created}) == 3
    assert {row["status"] for row in result["workers"].values()} == {"REVIEW_PENDING"}
    assert all(task["status"] == "review_pending" for task in store.state["tasks"])
    assert len(store.state["results"]) == 3
    assert result["patch_authorized"] is False and result["merge_deploy_authorized"] is False


def test_one_worker_failure_isolated_and_not_retried():
    store = MemoryStore()
    barrier = Barrier(3)
    def factory(task, lease, instruction, paths):
        return Worker(task, barrier, fail=(task["task_id"] == "task-b"))
    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda task, receipt: {"status": "PASS", "produced_sha": BASE},
    )
    statuses = {key: value["status"] for key, value in result["workers"].items()}
    assert statuses == {"task-a": "REVIEW_PENDING", "task-b": "FAILED", "task-c": "REVIEW_PENDING"}
    assert store.state["tasks"][1]["status"] == "failed"
    assert store.state["tasks"][0]["attempts"] == 1
    assert len(store.state["results"]) == 3


def test_invalid_worker_count_rejected_before_claim():
    store = MemoryStore()
    with pytest.raises(MultiLeaseRuntimeError, match="exact_worker_count"):
        run_parallel(
            store=store, workers=workers()[:2], catalog={"tasks": []},
            expected_base_sha=BASE, approval_verifier=lambda *_: True,
            worker_factory=lambda *_: None, max_workers=3,
        )
    assert store.state["revision"] == 0


def test_provisional_rea_receipts_keep_lease_active_and_preserve_patch():
    import base64
    import hashlib

    store = MemoryStore()
    barrier = Barrier(3)
    patch = b"diff --git a/tests/example.py b/tests/example.py\\n"
    encoded = base64.b64encode(patch).decode("ascii")

    class ProvisionalWorker:
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            barrier.wait(timeout=5)
            return {
                "task_id": task["task_id"],
                "base_sha": task["base_sha"],
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
                "result": {
                    "task_id": task["task_id"],
                    "base_sha": BASE,
                    "status": "BLOCKED",
                    "finalization_state": "PROVISIONAL",
                    "failure_reason": "rea_artifact_hold",
                    "produced_sha": BASE,
                    "run_nonce": "b" * 32,
                    "orca_lease": task["orca_lease"],
                },
                "patch_base64": encoded,
                "patch_sha256": hashlib.sha256(patch).hexdigest(),
                "changed_paths": ["tests/example.py"],
            }

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=lambda *args: ProvisionalWorker(), now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda *_: pytest.fail("provisional receipt must bypass final receipt validator"),
    )
    assert {row["status"] for row in result["workers"].values()} == {"PROVISIONAL_PENDING_REA"}
    assert all(row["rea_verification_required"] is True for row in result["workers"].values())
    assert all(row["patch_sha256"] == hashlib.sha256(patch).hexdigest() for row in result["workers"].values())
    assert all(base64.b64decode(row["patch_base64"]) == patch for row in result["workers"].values())
    assert all(task["status"] == "leased" for task in store.state["tasks"])
    assert len(store.state["leases"]) == 3
    assert store.state["results"] == []
