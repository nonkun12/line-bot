from __future__ import annotations

import hashlib
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from core.agent_runtime import MultiAgentRuntime
from core.isolated_worktree import WorktreeExecutionContext
from core.multi_agent import AgentResult, AgentRole, AgentTask
from core.worktree_executor import LeaseBoundWorktreeExecutor, LeaseBoundWorktreeRouter
from scripts.orca_multi_lease_queue import (
    claim_batch,
    complete_lease,
    fail_lease,
    new_state,
)
from scripts.orca_multi_lease_store import SQLiteMultiLeaseStore


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_repo(root: Path) -> tuple[Path, str]:
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "e2e@example.invalid")
    _git(repo, "config", "user.name", "E2E Trial")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "trial base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _task(task_id: str) -> AgentTask:
    return AgentTask(
        task_id=task_id,
        role=AgentRole.IMPLEMENTER,
        instruction=f"write isolated output for {task_id}",
    )


def _queue_task(task_id: str) -> dict:
    return {
        "task_id": task_id,
        "base_sha": BASE,
        "status": "queued",
        "attempts": 0,
        "max_attempts": 3,
        "active_lease_id": None,
        "approval": {
            "task_id": task_id,
            "base_sha": BASE,
            "approval_id": f"test-approval-{task_id}",
        },
    }


def _claim(store: SQLiteMultiLeaseStore, worker_rows: list[dict]) -> list[dict]:
    claims: list[dict] = []

    def transition(state: dict) -> dict:
        candidate, leases = claim_batch(
            state,
            expected_revision=state["revision"],
            workers=worker_rows,
            approval_verifier=lambda _approval, _task: True,
            task_validator=lambda _task: True,
            now=NOW,
        )
        claims.extend(leases)
        return candidate

    snapshot = store.snapshot()
    store.transact(expected_revision=snapshot["revision"], transition=transition)
    return claims


class _WritingWorker:
    def __init__(self, worktree_path: str, *, fail: bool) -> None:
        self.worktree_path = Path(worktree_path)
        self.fail = fail

    def execute(self, task: AgentTask) -> AgentResult:
        if self.fail:
            raise RuntimeError("injected worker failure")
        target = self.worktree_path / "out" / f"{task.task_id}.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"completed:{task.task_id}\n", encoding="utf-8")
        return AgentResult(task_id=task.task_id, success=True, summary="written")


def _lease_executor(
    lease: dict,
    worktree: Path,
    store: SQLiteMultiLeaseStore,
    *,
    fail: bool,
) -> LeaseBoundWorktreeExecutor:
    context = WorktreeExecutionContext(
        run_id=lease["run_id"],
        task_id=lease["task_id"],
        base_sha=lease["base_sha"],
        worktree_path=str(worktree),
        allowed_paths=(f"out/{lease['task_id']}.txt",),
    )
    return LeaseBoundWorktreeExecutor(
        context,
        lease_id=lease["lease_id"],
        owner=lease["owner"],
        store=store,
        executor_factory=lambda ctx: _WritingWorker(ctx.worktree_path, fail=fail),
        clock=lambda: NOW,
    )


def _record(store: SQLiteMultiLeaseStore, lease: dict, *, succeeded: bool) -> None:
    snapshot = store.snapshot()
    digest = hashlib.sha256(
        f"{lease['task_id']}:{'completed' if succeeded else 'failed'}".encode()
    ).hexdigest()

    def transition(state: dict) -> dict:
        args = {
            "expected_revision": state["revision"],
            "lease_id": lease["lease_id"],
            "owner": lease["owner"],
            "run_id": lease["run_id"],
            "base_sha": lease["base_sha"],
            "evidence_sha256": digest,
            "now": NOW,
        }
        if succeeded:
            return complete_lease(state, **args)
        return fail_lease(state, retryable=True, **args)

    store.transact(expected_revision=snapshot["revision"], transition=transition)


def test_three_worker_sqlite_lease_e2e_failure_isolation_and_retry(tmp_path: Path) -> None:
    repo, base = _make_repo(tmp_path)
    global BASE
    BASE = base
    store = SQLiteMultiLeaseStore(
        str(tmp_path / "queue.sqlite3"),
        new_state(tasks=[_queue_task(task_id) for task_id in ("task-a", "task-b", "task-c")]),
    )
    workers = [
        {"owner": f"worker-{suffix}", "run_id": "trial-001", "source_run_id": "515000", "source_run_attempt": 1}
        for suffix in ("a", "b", "c")
    ]
    leases = _claim(store, workers)
    by_task = {lease["task_id"]: lease for lease in leases}

    worktrees = {task_id: tmp_path / f"wt-{task_id}" for task_id in by_task}
    executors = []
    for task_id, lease in by_task.items():
        worktree = worktrees[task_id]
        _git(repo, "worktree", "add", "--detach", str(worktree), base)
        executors.append(
            _lease_executor(lease, worktree, store, fail=(task_id == "task-b"))
        )

    try:
        runtime = MultiAgentRuntime(
            {},
            max_workers=3,
            max_rounds=1,
            worktree_router=LeaseBoundWorktreeRouter(tuple(executors)),
        )
        tasks = [_task(task_id) for task_id in ("task-a", "task-b", "task-c")]
        report = runtime.run(tasks)

        assert not report.success
        assert report.failed_task_id == "task-b"
        assert (worktrees["task-a"] / "out/task-a.txt").is_file()
        assert not (worktrees["task-b"] / "out/task-b.txt").exists()
        assert (worktrees["task-c"] / "out/task-c.txt").is_file()

        for task_id, lease in by_task.items():
            _record(
                store,
                lease,
                succeeded=(worktrees[task_id] / "out" / f"{task_id}.txt").is_file(),
            )

        persisted = store.snapshot()
        statuses = {task["task_id"]: task["status"] for task in persisted["tasks"]}
        assert statuses == {
            "task-a": "review_pending",
            "task-b": "queued",
            "task-c": "review_pending",
        }
        assert len(persisted["results"]) == 3
        assert {result["status"] for result in persisted["results"]} == {
            "completed",
            "failed",
        }
    finally:
        for worktree in worktrees.values():
            _git(repo, "worktree", "remove", "--force", str(worktree))

    retry_lease = _claim(
        store,
        [{"owner": "worker-b-retry", "run_id": "trial-002", "source_run_id": "515000", "source_run_attempt": 1}],
    )[0]
    retry_worktree = tmp_path / "wt-task-b-retry"
    _git(repo, "worktree", "add", "--detach", str(retry_worktree), base)
    try:
        retry_executor = _lease_executor(retry_lease, retry_worktree, store, fail=False)
        retry_runtime = MultiAgentRuntime(
            {},
            max_workers=1,
            max_rounds=1,
            worktree_router=LeaseBoundWorktreeRouter((retry_executor,)),
        )
        retry_report = retry_runtime.run((_task("task-b"),))
        assert retry_report.success
        assert (retry_worktree / "out/task-b.txt").is_file()
        _record(store, retry_lease, succeeded=True)
    finally:
        _git(repo, "worktree", "remove", "--force", str(retry_worktree))

    final_state = store.snapshot()
    final_statuses = {task["task_id"]: task["status"] for task in final_state["tasks"]}
    assert final_statuses == {
        "task-a": "review_pending",
        "task-b": "review_pending",
        "task-c": "review_pending",
    }
    assert final_state["leases"] == {}
    assert len(final_state["results"]) == 4
    assert _git(repo, "rev-parse", "HEAD") == base
