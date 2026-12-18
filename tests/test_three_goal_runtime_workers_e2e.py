from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from core.agent_runtime import MultiAgentRuntime
from core.isolated_worktree import WorktreeExecutionContext
from core.multi_agent import AgentResult, AgentRole, AgentTask
from core.worktree_executor import LeaseBoundWorktreeExecutor, LeaseBoundWorktreeRouter
from scripts import goal_runtime_bridge as bridge
from scripts import orca_goal_runtime_adapter as adapter
from scripts.orca_multi_lease_queue import claim_batch, complete_lease, new_state
from scripts.orca_multi_lease_store import SQLiteMultiLeaseStore


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _claim(store: SQLiteMultiLeaseStore, workers: list[dict]) -> list[dict]:
    snapshot = store.snapshot()

    def transition(state: dict) -> dict:
        _, leases = claim_batch(
            state,
            expected_revision=state["revision"],
            workers=workers,
            approval_verifier=lambda _approval, _task: True,
            task_validator=lambda _task: True,
            now=NOW,
        )
        transition.leases = leases
        return _

    transition.leases = []
    store.transact(expected_revision=snapshot["revision"], transition=transition)
    return transition.leases


def test_three_goal_runtime_workers_use_independent_worktrees_and_task_queues(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "goal-runtime@example.invalid")
    _git(repo, "config", "user.name", "Goal Runtime E2E")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "goal runtime integration base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setenv("GITHUB_SHA", base_sha)
    monkeypatch.setenv("GITHUB_ACTOR", "goal-runtime-e2e")
    monkeypatch.setenv("GITHUB_RUN_ID", "goal-runtime-e2e")
    monkeypatch.setattr(adapter, "validate_execution_environment", lambda: None)
    monkeypatch.setattr(
        bridge,
        "_record_preflight_rea",
        lambda path, expected_sha, *, root=bridge.ROOT: {
            "gate": "PASS", "target_sha": expected_sha, "reason_code": None,
            "scanner_status": "PASS", "finding_count": 0, "blocking_count": 0,
        },
    )
    monkeypatch.setattr(
        bridge, "_valid_success",
        lambda row, task_id: row.get("task_id") == task_id and row.get("status") == "PASS",
    )

    task_ids = ("goal-a", "goal-b", "goal-c")
    queue_tasks = [{
        "task_id": task_id,
        "base_sha": base_sha,
        "status": "queued",
        "attempts": 0,
        "max_attempts": 2,
        "active_lease_id": None,
        "approval": {
            "task_id": task_id,
            "base_sha": base_sha,
            "approval_id": "test-only-" + task_id,
        },
    } for task_id in task_ids]
    store = SQLiteMultiLeaseStore(
        str(tmp_path / "leases.sqlite3"),
        new_state(tasks=queue_tasks),
    )
    leases = _claim(store, [
        {"owner": "github-actions:goal-runtime-e2e:worker-a", "run_id": "goal-runtime-e2e"},
        {"owner": "github-actions:goal-runtime-e2e:worker-b", "run_id": "goal-runtime-e2e"},
        {"owner": "github-actions:goal-runtime-e2e:worker-c", "run_id": "goal-runtime-e2e"},
    ])
    lease_by_task = {lease["task_id"]: lease for lease in leases}
    assert set(lease_by_task) == set(task_ids)

    worktrees: dict[str, Path] = {}
    executors = []
    expected_roots: dict[str, str] = {}
    for task_id in task_ids:
        worktree = tmp_path / ("wt-" + task_id)
        _git(repo, "worktree", "add", "--detach", str(worktree), base_sha)
        worktrees[task_id] = worktree
        expected_roots[task_id] = str(worktree.resolve())
        worker_dir = tmp_path / ("worker-" + task_id)
        worker_dir.mkdir()
        allowed = ["tests/test_" + task_id.replace("-", "_") + ".py"]
        instruction = "Run bounded Goal Runtime integration task " + task_id
        catalog = worker_dir / "catalog.json"
        catalog.write_text(json.dumps({"tasks": [{
            "id": task_id,
            "instruction": instruction,
            "allowed_paths": allowed,
            "execution_approved": True,
        }]}), encoding="utf-8")
        state_path = worker_dir / "state.json"
        state_path.write_text(json.dumps({"completed": []}), encoding="utf-8")
        worker = adapter.GoalRuntimeWorker(
            catalog_path=catalog,
            state_path=state_path,
            stop_file=worker_dir / "stop",
            goal_state_output=worker_dir / "goal-state.json",
            results_path=worker_dir / "results.jsonl",
            root=worktree,
        )

        class GoalWorkerExecutor:
            def __init__(self, assigned_worker, assigned_instruction, assigned_allowed):
                self.worker = assigned_worker
                self.instruction = assigned_instruction
                self.allowed = assigned_allowed

            def execute(self, task: AgentTask) -> AgentResult:
                receipt = self.worker.run_claimed_task(
                    task={
                        "task_id": task.task_id,
                        "base_sha": base_sha,
                        "orca_lease": lease_by_task[task.task_id],
                        "approval": {"task_id": task.task_id, "base_sha": base_sha, "signature": "test-only"},
                    },
                    instruction=self.instruction,
                    allowed_paths=self.allowed,
                )
                if receipt["result"].get("status") != "PASS":
                    raise AssertionError("Goal Runtime did not produce PASS")
                return AgentResult(
                    task_id=task.task_id,
                    success=True,
                    summary="Goal Runtime PASS",
                )

        lease = lease_by_task[task_id]
        context = WorktreeExecutionContext(
            run_id=lease["run_id"],
            task_id=task_id,
            base_sha=base_sha,
            worktree_path=str(worktree.resolve()),
            allowed_paths=tuple(allowed),
        )
        executors.append(LeaseBoundWorktreeExecutor(
            context,
            lease_id=lease["lease_id"],
            owner=lease["owner"],
            store=store,
            executor_factory=lambda _context, executor=GoalWorkerExecutor(worker, instruction, allowed): executor,
            clock=lambda: NOW,
        ))

    observed: list[tuple[str, str]] = []
    observed_lock = threading.Lock()
    real_run = subprocess.run

    def intercept_child(command, *args, **kwargs):
        if (
            isinstance(command, (list, tuple))
            and len(command) >= 2
            and command[1] == "scripts/run_minimal_autonomous_loop.py"
        ):
            cwd = str(Path(kwargs["cwd"]).resolve())
            child_env = kwargs["env"]
            queue_path = Path(child_env["AUTONOMOUS_LOOP_TASK_QUEUE"])
            queue = json.loads(queue_path.read_text(encoding="utf-8"))
            task_id = queue["tasks"][0]["id"]
            result_path = Path(command[command.index("--results") + 1])
            result_path.write_text(json.dumps({
                "task_id": task_id,
                "status": "PASS",
                "exit_code": 0,
                "base_sha": base_sha,
                "produced_sha": base_sha,
                "run_nonce": hashlib.sha256(task_id.encode()).hexdigest()[:32],
            }) + "\n", encoding="utf-8")
            with observed_lock:
                observed.append((task_id, cwd))
            return SimpleNamespace(returncode=0)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(bridge.subprocess, "run", intercept_child)
    try:
        runtime = MultiAgentRuntime(
            {},
            max_workers=3,
            max_rounds=1,
            worktree_router=LeaseBoundWorktreeRouter(tuple(executors)),
        )
        report = runtime.run(tuple(
            AgentTask(
                task_id=task_id,
                role=AgentRole.IMPLEMENTER,
                instruction="Run bounded Goal Runtime integration task " + task_id,
            )
            for task_id in task_ids
        ))
        assert report.success
        assert {task_id for task_id, _ in observed} == set(task_ids)
        assert dict(observed) == expected_roots
        assert len({root for _, root in observed}) == 3

        for lease in leases:
            snapshot = store.snapshot()
            digest = hashlib.sha256(("goal-runtime-pass:" + lease["task_id"]).encode()).hexdigest()
            store.transact(
                expected_revision=snapshot["revision"],
                transition=lambda state, lease=lease, digest=digest: complete_lease(
                    state,
                    expected_revision=state["revision"],
                    lease_id=lease["lease_id"],
                    owner=lease["owner"],
                    run_id=lease["run_id"],
                    base_sha=lease["base_sha"],
                    evidence_sha256=digest,
                    now=NOW,
                ),
            )
        final = store.snapshot()
        assert {task["status"] for task in final["tasks"]} == {"review_pending"}
        assert final["leases"] == {}
        assert len(final["results"]) == 3
    finally:
        for worktree in worktrees.values():
            _git(repo, "worktree", "remove", "--force", str(worktree))
