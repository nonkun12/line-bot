from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

from scripts import orca_goal_runtime_adapter as adapter


def test_goal_runtime_worker_passes_assigned_worktree_root_to_runner(
    tmp_path: Path, monkeypatch
) -> None:
    base_sha = os.environ.get("GITHUB_SHA", "a" * 40)
    worktree = tmp_path / "worker-worktree"
    worktree.mkdir()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "tasks": [{
            "id": "task-root",
            "instruction": "run bounded task",
            "allowed_paths": ["tests/"],
            "execution_approved": True,
        }]
    }), encoding="utf-8")
    results = tmp_path / "results.jsonl"
    observed: dict[str, str] = {}

    def runner(args) -> int:
        observed["root"] = str(args.root)
        args.results.write_text(json.dumps({
            "task_id": "task-root",
            "status": "PASS",
            "exit_code": 0,
            "base_sha": base_sha,
            "produced_sha": base_sha,
            "run_nonce": "b" * 32,
        }) + "\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(adapter, "validate_execution_environment", lambda: None)
    monkeypatch.setenv("GITHUB_SHA", base_sha)
    monkeypatch.setenv("GITHUB_ACTOR", "test-worker")
    monkeypatch.setenv("GITHUB_RUN_ID", "test-run")
    worker = adapter.GoalRuntimeWorker(
        catalog_path=catalog,
        state_path=tmp_path / "state.json",
        stop_file=tmp_path / "stop",
        goal_state_output=tmp_path / "goal-state.json",
        results_path=results,
        runner=runner,
        current_sha=lambda: base_sha,
        root=worktree,
    )
    receipt = worker.run_claimed_task(
        task={
            "task_id": "task-root",
            "base_sha": base_sha,
            "orca_lease": {"lease_id": "c" * 64, "owner": "github-actions:test-worker:worker-1", "run_id": "test-run"},
            "approval": {"task_id": "task-root", "base_sha": base_sha, "signature": "mocked-upstream-verification"},
        },
        instruction="run bounded task",
        allowed_paths=["tests/"],
    )

    assert observed["root"] == str(worktree)
    assert receipt["task_id"] == "task-root"
    assert receipt["result"]["status"] == "PASS"
