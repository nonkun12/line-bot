"""Concurrency contract for durable Orca admission.

This uses a shared compare-and-swap store double. It verifies that two
independent runtimes reading the same revision cannot both commit admission.
It does not claim that run-local policy-admission uses this durable queue.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from scripts.orca_github_queue_store import QueueStateConflict
from scripts.orca_queue_runtime import OrcaQueueRuntime


BASE_SHA = "a" * 40
INSTRUCTION_SHA = "b" * 64
APPROVAL = {
    "approval_id": "parallel-approval-1",
    "task_id": "parallel-task-1",
    "base_sha": BASE_SHA,
    "allowed_paths": ["tests/test_orca_queue_engine.py"],
    "instruction_sha256": INSTRUCTION_SHA,
    "expires_at": "2099-01-01T00:00:00Z",
}
TASK = {
    "task_id": "parallel-task-1",
    "base_sha": BASE_SHA,
    "allowed_paths": ["tests/test_orca_queue_engine.py"],
    "instruction_sha256": INSTRUCTION_SHA,
}
INITIAL = {
    "schema_version": 1,
    "revision": 1,
    "global_hold": False,
    "emergency_stop": False,
    "emergency_stop_event": None,
    "tasks": [],
    "active_lease": None,
    "consumed_approval_ids": [],
}


class SharedCasStore:
    """Two callers receive one snapshot; only one ref-CAS commit may win."""

    def __init__(self):
        self._lock = threading.Lock()
        self._both_loaded = threading.Barrier(2)
        self._sha = "c" * 40
        self._state = INITIAL

    def load(self):
        with self._lock:
            sha = self._sha
            state = self._state.copy()
        self._both_loaded.wait(timeout=5)
        return sha, state

    def commit(self, *, expected_ref_sha, new_state):
        with self._lock:
            if expected_ref_sha != self._sha:
                raise QueueStateConflict("queue_state_ref_changed")
            assert new_state["revision"] == self._state["revision"] + 1
            self._state = new_state
            self._sha = "d" * 40
            return self._sha

    @property
    def state(self):
        with self._lock:
            return self._state


def test_two_independent_runtimes_cannot_double_admit_same_signed_task():
    store = SharedCasStore()
    verifier = lambda _approval, _task: True
    runtimes = [
        OrcaQueueRuntime(store=store, approval_verifier=verifier),
        OrcaQueueRuntime(store=store, approval_verifier=verifier),
    ]

    def admit(runtime):
        return runtime.admit(TASK, APPROVAL, now=datetime(2026, 12, 12, tzinfo=timezone.utc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(admit, runtime) for runtime in runtimes]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(("COMMITTED", future.result()))
            except QueueStateConflict as exc:
                outcomes.append(("CONFLICT", str(exc)))

    assert sorted(item[0] for item in outcomes) == ["COMMITTED", "CONFLICT"]
    final = store.state
    assert final["revision"] == 2
    assert [item["task_id"] for item in final["tasks"]] == [TASK["task_id"]]
    assert [item["approval_id"] for item in final["tasks"]] == [APPROVAL["approval_id"]]
    assert final["consumed_approval_ids"] == [APPROVAL["approval_id"]]
