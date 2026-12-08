from datetime import datetime, timezone

from scripts.orca_queue_runtime import OrcaQueueRuntime


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


class MemoryStore:
    def __init__(self):
        self.sha = "a" * 40
        self.state = {
            "schema_version": 1, "revision": 1, "global_hold": False,
            "emergency_stop": False, "emergency_stop_event": None,
            "tasks": [], "active_lease": None, "consumed_approval_ids": [],
        }
    def load(self):
        return self.sha, self.state
    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.sha
        self.state = new_state
        self.sha = chr(ord(self.sha[0]) + 1) * 40
        return self.sha


def test_runtime_connects_verified_admission_claim_and_completion_to_store():
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    task = {
        "task_id": "task-1", "base_sha": "b" * 40,
        "allowed_paths": ["tests/test_orca_queue_engine.py"],
        "instruction_sha256": "c" * 64,
    }
    approval = {
        "approval_id": "approval-1", "task_id": "task-1",
        "base_sha": "b" * 40, "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["consumed_approval_ids"] == ["approval-1"]

    _, claimed = runtime.claim(owner="worker", run_id="run-1", now=NOW)
    assert claimed["task_id"] == "task-1"
    assert store.state["active_lease"]["owner"] == "worker"

    runtime.complete(task_id="task-1", owner="worker", run_id="run-1", now=NOW)
    assert store.state["tasks"][0]["status"] == "done"
    assert store.state["active_lease"] is None


def test_runtime_fails_closed_when_store_revision_conflicts():
    class ConflictingStore(MemoryStore):
        def commit(self, *, expected_ref_sha, new_state):
            raise RuntimeError("queue_state_ref_conflict")
    runtime = OrcaQueueRuntime(store=ConflictingStore(), approval_verifier=lambda *_: True)
    task = {"task_id": "t", "base_sha": "b" * 40, "allowed_paths": ["tests/test_x.py"],
            "instruction_sha256": "c" * 64}
    approval = {"approval_id": "a", "task_id": "t", "base_sha": "b" * 40,
                "allowed_paths": task["allowed_paths"],
                "instruction_sha256": task["instruction_sha256"], "expires_at": "2026-12-08T13:00:00Z"}
    try:
        runtime.admit(task, approval, now=NOW)
    except RuntimeError as exc:
        assert "conflict" in str(exc)
    else:
        raise AssertionError("CAS conflict must stop admission")
