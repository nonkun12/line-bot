from __future__ import annotations

import subprocess
from datetime import datetime, timezone, timedelta

import pytest

from core.isolated_worktree import WorktreeExecutionContext
from core.multi_agent import AgentResult, AgentRole, AgentTask
from core.worktree_executor import (
    LeaseBoundWorktreeExecutor, WorktreeExecutorError,
)


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


def _git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True,
        capture_output=True, text=True,
    ).stdout.strip()


def _worktree(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "tests@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "core").mkdir()
    (repo / "core" / "seed.py").write_text("SEED = True\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "seed")
    base = _git(repo, "rev-parse", "HEAD")
    worker = tmp_path / "worker"
    _git(repo, "worktree", "add", "--detach", str(worker), base)
    return worker, base


def _fixture(tmp_path, *, expiry=NOW + timedelta(minutes=5), task_id="task-1"):
    from scripts.orca_multi_lease_queue import new_state, claim_batch
    from scripts.orca_multi_lease_store import SQLiteMultiLeaseStore

    worker, base = _worktree(tmp_path)
    task_data = {
        "task_id": task_id, "base_sha": base, "status": "queued",
        "attempts": 0, "max_attempts": 2, "active_lease_id": None,
        "approval": {"task_id": task_id, "base_sha": base},
    }
    state = new_state(tasks=[task_data])
    claimed, leases = claim_batch(
        state, expected_revision=0, workers=[{"owner": "worker-1", "run_id": "run-1", "source_run_id": "515000", "source_run_attempt": 1}],
        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
        lease_seconds=300, now=NOW,
    )
    lease = leases[0]
    if expiry != NOW + timedelta(minutes=5):
        lease["expires_at"] = expiry.isoformat().replace("+00:00", "Z")
        claimed["leases"][lease["lease_id"]]["expires_at"] = lease["expires_at"]
    store = SQLiteMultiLeaseStore(str(tmp_path / "queue.sqlite"), claimed)
    context = WorktreeExecutionContext(
        run_id="run-1", task_id=task_id, base_sha=base,
        worktree_path=str(worker), allowed_paths=("core",),
    )
    class Writer:
        def execute(self, task):
            (worker / "core" / "output.py").write_text("VALUE = 1\n")
            return AgentResult(task.task_id, True, "written")
    return store, lease, context, lambda _ctx: Writer(), worker


def _adapter(store, lease, context, factory, **kwargs):
    return LeaseBoundWorktreeExecutor(
        context, lease_id=lease["lease_id"], owner=lease["owner"],
        store=store, executor_factory=factory, clock=kwargs.get("clock", lambda: NOW),
    )


def test_live_lease_allows_scoped_worktree_execution(tmp_path):
    store, lease, context, factory, worker = _fixture(tmp_path)
    result = _adapter(store, lease, context, factory).execute(
        AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded")
    )
    assert result.success
    assert (worker / "core" / "output.py").is_file()
    assert store.snapshot()["tasks"][0]["status"] == "leased"


@pytest.mark.parametrize("mutation,reason", [
    (lambda s, l: s["leases"].pop(l["lease_id"]), "lease_not_active"),
    (lambda s, l: s["leases"][l["lease_id"]].update(owner="intruder"), "lease_context_binding_mismatch"),
    (lambda s, l: s["leases"][l["lease_id"]].update(run_id="foreign"), "lease_context_binding_mismatch"),
    (lambda s, l: s["leases"][l["lease_id"]].update(base_sha="f" * 40), "lease_context_binding_mismatch"),
    (lambda s, l: s["tasks"][0].update(active_lease_id="e" * 64), "lease_task_binding_mismatch"),
])
def test_invalid_lease_binding_fails_before_worker(tmp_path, mutation, reason):
    store, lease, context, factory, _ = _fixture(tmp_path)
    state = store.snapshot()
    mutation(state, lease)
    # Seed a deliberately corrupted snapshot store to test fail-closed reads.
    class SnapshotStore:
        def snapshot(self):
            return state
    called = []
    adapter = LeaseBoundWorktreeExecutor(
        context, lease_id=lease["lease_id"], owner=lease["owner"],
        store=SnapshotStore(), executor_factory=lambda c: called.append(c),
        clock=lambda: NOW,
    )
    with pytest.raises(WorktreeExecutorError, match=reason):
        adapter.execute(AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded"))
    assert called == []


def test_expired_lease_fails_before_worker(tmp_path):
    store, lease, context, factory, _ = _fixture(tmp_path, expiry=NOW - timedelta(seconds=1))
    called = []
    adapter = _adapter(store, lease, context, lambda c: called.append(c))
    with pytest.raises(WorktreeExecutorError, match="lease_expired"):
        adapter.execute(AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded"))
    assert called == []


def test_lease_expiring_during_execution_quarantines_result(tmp_path):
    store, lease, context, factory, _ = _fixture(tmp_path)
    ticks = iter([NOW, NOW + timedelta(minutes=6)])
    adapter = _adapter(store, lease, context, factory, clock=lambda: next(ticks))
    with pytest.raises(WorktreeExecutorError, match="lease_lost_after_execution:lease_expired"):
        adapter.execute(AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded"))


def test_context_mismatch_is_rejected(tmp_path):
    store, lease, context, factory, _ = _fixture(tmp_path)
    wrong = WorktreeExecutionContext(
        run_id="foreign-run", task_id=context.task_id, base_sha=context.base_sha,
        worktree_path=context.worktree_path, allowed_paths=context.allowed_paths,
    )
    with pytest.raises(WorktreeExecutorError, match="lease_context_binding_mismatch"):
        _adapter(store, lease, wrong, factory).execute(
            AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded")
        )


def test_runtime_allows_three_parallel_tasks_only_through_lease_router(tmp_path):
    from threading import Barrier, Lock
    from core.agent_runtime import MultiAgentRuntime
    from core.multi_agent import AgentRole, AgentTask
    from core.worktree_executor import LeaseBoundWorktreeRouter

    barrier = Barrier(3)
    lock = Lock()
    entered = []
    bindings = []
    tasks = []
    for index in range(3):
        root = tmp_path / f"worker-{index}"
        root.mkdir()
        store, lease, context, _, worker = _fixture(root, task_id=f"task-{index}")
        class ConcurrentWriter:
            def __init__(self, worktree):
                self.worktree = worktree
            def execute(self, task):
                with lock:
                    entered.append(task.task_id)
                barrier.wait(timeout=5)
                (self.worktree / "core" / f"{task.task_id}.py").write_text("OK = True\\n")
                return AgentResult(task.task_id, True, "done")
        bindings.append(LeaseBoundWorktreeExecutor(
            context, lease_id=lease["lease_id"], owner=lease["owner"],
            store=store, executor_factory=lambda _ctx, w=worker: ConcurrentWriter(w),
            clock=lambda: NOW,
        ))
        tasks.append(AgentTask(
            f"task-{index}", AgentRole.IMPLEMENTER, "bounded",
            resources=frozenset({f"core/{index}.py"}),
        ))

    router = LeaseBoundWorktreeRouter(tuple(bindings))
    runtime = MultiAgentRuntime({}, max_workers=3, worktree_router=router)
    report = runtime.run(tasks)
    assert report.success
    assert len(report.completed) == 3
    assert set(entered) == {task.task_id for task in tasks}


def test_runtime_parallelism_rejects_unleased_or_incomplete_routing():
    from core.agent_runtime import MultiAgentRuntime
    from core.worktree_executor import LeaseBoundWorktreeRouter

    with pytest.raises(ValueError, match="lease-bound"):
        MultiAgentRuntime({}, max_workers=2)
    with pytest.raises(WorktreeExecutorError, match="requires_live_lease_executor"):
        LeaseBoundWorktreeRouter((object(),))
    with pytest.raises(WorktreeExecutorError, match="max_three_workers"):
        LeaseBoundWorktreeRouter((object(), object(), object(), object()))


def test_runtime_router_must_cover_exact_task_set(tmp_path):
    from core.agent_runtime import MultiAgentRuntime
    from core.multi_agent import AgentRole, AgentTask
    from core.worktree_executor import LeaseBoundWorktreeRouter

    store, lease, context, factory, _ = _fixture(tmp_path)
    router = LeaseBoundWorktreeRouter((
        LeaseBoundWorktreeExecutor(
            context, lease_id=lease["lease_id"], owner=lease["owner"],
            store=store, executor_factory=factory, clock=lambda: NOW,
        ),
    ))
    runtime = MultiAgentRuntime({}, max_workers=2, worktree_router=router)
    report = runtime.run([
        AgentTask("task-1", AgentRole.IMPLEMENTER, "bounded"),
        AgentTask("unassigned", AgentRole.IMPLEMENTER, "must not fall back"),
    ])
    assert not report.success
    assert report.completed == ()
    assert "exactly cover" in (report.error or "")
