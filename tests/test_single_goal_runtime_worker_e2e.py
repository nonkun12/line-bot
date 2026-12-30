from __future__ import annotations

import hashlib
import json
import subprocess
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


NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_single_goal_runtime_worker_executes_exactly_one_approved_task_end_to_end(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "single-goal-runtime@example.invalid")
    _git(repo, "config", "user.name", "Single Goal Runtime E2E")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "single worker integration base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setenv("GITHUB_SHA", base_sha)
    monkeypatch.setattr(adapter, "validate_execution_environment", lambda: None)
    monkeypatch.setattr(
        bridge,
        "_record_preflight_rea",
        lambda path, expected_sha, *, root=bridge.ROOT: {
            "gate": "PASS",
            "target_sha": expected_sha,
            "reason_code": None,
            "scanner_status": "PASS",
            "finding_count": 0,
            "blocking_count": 0,
        },
    )
    monkeypatch.setattr(
        bridge,
        "_valid_success",
        lambda row, task_id: row.get("task_id") == task_id and row.get("status") == "PASS",
    )

    task_id = "single-goal-e2e"
    queued_task = {
        "task_id": task_id,
        "base_sha": base_sha,
        "status": "queued",
        "attempts": 0,
        "max_attempts": 1,
        "active_lease_id": None,
        "approval": {
            "task_id": task_id,
            "base_sha": base_sha,
            "approval_id": "test-only-" + task_id,
        },
    }
    unrelated_task = {
        **queued_task,
        "task_id": "must-remain-queued",
        "approval": {
            "task_id": "must-remain-queued",
            "base_sha": base_sha,
            "approval_id": "test-only-must-remain-queued",
        },
    }
    store = SQLiteMultiLeaseStore(
        str(tmp_path / "leases.sqlite3"),
        new_state(tasks=[queued_task, unrelated_task]),
    )
    snapshot = store.snapshot()
    claimed: list[dict] = []

    def claim_one(state: dict) -> dict:
        updated, leases = claim_batch(
            state,
            expected_revision=state["revision"],
            workers=[{
                "owner": "single-goal-worker",
                "run_id": "single-goal-runtime-e2e",
                "source_run_id": "527700",
                "source_run_attempt": 1,
            }],
            approval_verifier=lambda _approval, _task: True,
            task_validator=lambda _task: True,
            now=NOW,
        )
        claimed.extend(leases)
        return updated

    store.transact(expected_revision=snapshot["revision"], transition=claim_one)
    assert len(claimed) == 1
    lease = claimed[0]
    assert lease["task_id"] == task_id

    worktree = tmp_path / "single-worker-worktree"
    _git(repo, "worktree", "add", "--detach", str(worktree), base_sha)
    worker_dir = tmp_path / "worker"
    worker_dir.mkdir()
    allowed = ["tests/test_single_goal_runtime_worker_e2e.py"]
    instruction = "Run the bounded single-worker Goal Runtime E2E task."
    catalog = worker_dir / "catalog.json"
    catalog.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": allowed,
        "execution_approved": True,
    }]}), encoding="utf-8")
    state_path = worker_dir / "state.json"
    state_path.write_text(json.dumps({"completed": []}), encoding="utf-8")
    results_path = worker_dir / "results.jsonl"
    worker = adapter.GoalRuntimeWorker(
        catalog_path=catalog,
        state_path=state_path,
        stop_file=worker_dir / "stop",
        goal_state_output=worker_dir / "goal-state.json",
        results_path=results_path,
        root=worktree,
    )

    class SingleGoalWorkerExecutor:
        def execute(self, task: AgentTask) -> AgentResult:
            receipt = worker.run_claimed_task(
                task={
                    "task_id": task.task_id,
                    "base_sha": base_sha,
                    "orca_lease": lease,
                },
                instruction=instruction,
                allowed_paths=allowed,
            )
            assert receipt["result"]["status"] == "PASS"
            return AgentResult(
                task_id=task.task_id,
                success=True,
                summary="Single Goal Runtime PASS",
            )

    context = WorktreeExecutionContext(
        run_id=lease["run_id"],
        task_id=task_id,
        base_sha=base_sha,
        worktree_path=str(worktree.resolve()),
        allowed_paths=tuple(allowed),
    )
    executor = LeaseBoundWorktreeExecutor(
        context,
        lease_id=lease["lease_id"],
        owner=lease["owner"],
        store=store,
        executor_factory=lambda _context: SingleGoalWorkerExecutor(),
        clock=lambda: NOW,
    )

    real_run = subprocess.run
    child_invocations: list[tuple[str, str]] = []

    def intercept_child(command, *args, **kwargs):
        if (
            isinstance(command, (list, tuple))
            and len(command) >= 2
            and command[1] == "scripts/run_minimal_autonomous_loop.py"
        ):
            queue_path = Path(kwargs["env"]["AUTONOMOUS_LOOP_TASK_QUEUE"])
            runtime_queue = json.loads(queue_path.read_text(encoding="utf-8"))
            assert [item["id"] for item in runtime_queue["tasks"]] == [task_id]
            result_path = Path(command[command.index("--results") + 1])
            result_path.write_text(json.dumps({
                "task_id": task_id,
                "status": "PASS",
                "exit_code": 0,
                "base_sha": base_sha,
                "produced_sha": base_sha,
                "run_nonce": hashlib.sha256(task_id.encode()).hexdigest()[:32],
            }) + "\n", encoding="utf-8")
            child_invocations.append((task_id, str(Path(kwargs["cwd"]).resolve())))
            return SimpleNamespace(returncode=0)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(bridge.subprocess, "run", intercept_child)
    try:
        report = MultiAgentRuntime(
            {},
            max_workers=1,
            max_rounds=1,
            worktree_router=LeaseBoundWorktreeRouter((executor,)),
        ).run((AgentTask(
            task_id=task_id,
            role=AgentRole.IMPLEMENTER,
            instruction=instruction,
        ),))

        assert report.success
        assert child_invocations == [(task_id, str(worktree.resolve()))]
        assert results_path.exists()
        result_rows = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines()]
        assert len(result_rows) == 1
        assert result_rows[0]["task_id"] == task_id
        assert result_rows[0]["status"] == "PASS"

        snapshot = store.snapshot()
        digest = hashlib.sha256(("single-goal-runtime-pass:" + task_id).encode()).hexdigest()
        store.transact(
            expected_revision=snapshot["revision"],
            transition=lambda state: complete_lease(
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
        by_id = {item["task_id"]: item for item in final["tasks"]}
        assert by_id[task_id]["status"] == "review_pending"
        assert by_id["must-remain-queued"]["status"] == "queued"
        assert final["leases"] == {}
        assert len(final["results"]) == 1
    finally:
        _git(repo, "worktree", "remove", "--force", str(worktree))
