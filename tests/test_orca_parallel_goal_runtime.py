import base64
import subprocess
from pathlib import Path

import pytest

from scripts.orca_parallel_goal_runtime import (
    IsolatedGoalRuntimeError, isolated_goal_runtime_worker_factory,
)


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True,
        capture_output=True, text=True,
    ).stdout.strip()


def make_repo(path):
    path.mkdir()
    git(path, "init")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "Test")
    (path / ".github").mkdir()
    (path / ".github/autonomous-loop-task-catalog.json").write_text('{"tasks": []}\n')
    (path / "tests").mkdir()
    (path / "tests/__init__.py").write_text("")
    git(path, "add", ".")
    git(path, "commit", "-m", "base")
    return git(path, "rev-parse", "HEAD")


def test_isolated_worker_uses_and_removes_unique_git_worktree(tmp_path, monkeypatch):
    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    seen = []

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            self.root = Path(kwargs["root"])
            seen.append(self.root)
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            assert git(self.root, "rev-parse", "HEAD") == base
            (self.root / "tests/worker-output.txt").write_text("isolated")
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    recovery = tmp_path / "canonical-recovery.json"
    recovery.write_text(
        '{"schema_version": 1, "tasks": {}, "checkpoint": null}\n', encoding="utf-8"
    )
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, recovery_ai_state_path=recovery
    )
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    result = worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert result["task_id"] == "one"
    assert result["changed_paths"] == ["tests/worker-output.txt"]
    patch = base64.b64decode(result["patch_base64"], validate=True)
    assert b"isolated" in patch
    assert len(result["patch_sha256"]) == 64
    assert len(seen) == 1 and not seen[0].exists()
    assert git(repo, "rev-parse", "HEAD") == base
    assert not (repo / "tests/worker-output.txt").exists()


def test_isolated_worker_initializes_goal_runtime_state_before_run(tmp_path, monkeypatch):
    """The bridge reads state before claiming; a missing file becomes ValueError."""
    import json

    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    state_paths = []

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            state_paths.append(Path(kwargs["state_path"]))

        def run_claimed_task(self, *, task, instruction, allowed_paths):
            path = state_paths[-1]
            assert path.is_file(), "goal runtime state must exist before the worker runs"
            assert json.loads(path.read_text(encoding="utf-8")) == {"completed": []}
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    recovery = tmp_path / "canonical-recovery.json"
    recovery.write_text(
        '{"schema_version": 1, "tasks": {}, "checkpoint": null}\n', encoding="utf-8"
    )
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, recovery_ai_state_path=recovery
    )
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    result = worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert result["task_id"] == "one"
    assert len(state_paths) == 1


def test_isolated_worker_receives_private_recovery_ai_snapshot(tmp_path, monkeypatch):
    import json
    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    recovery = tmp_path / "canonical-recovery.json"
    snapshot = {
        "schema_version": 1,
        "checkpoint": None,
        "tasks": {"one": {"held": False, "consecutive_failures": 1}},
    }
    recovery.write_text(json.dumps(snapshot), encoding="utf-8")
    seen = []

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            self.recovery_path = Path(kwargs["state_path"]).parent / "recovery-ai-state.json"

        def run_claimed_task(self, *, task, instruction, allowed_paths):
            assert self.recovery_path.is_file()
            assert json.loads(self.recovery_path.read_text(encoding="utf-8")) == snapshot
            seen.append(self.recovery_path)
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, recovery_ai_state_path=recovery,
    )
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    result = worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert result["task_id"] == "one"
    assert result["_local_recovery_ai_state"] == snapshot
    assert len(seen) == 1 and not seen[0].exists()
    assert json.loads(recovery.read_text(encoding="utf-8")) == snapshot


def test_isolated_worker_rejects_missing_or_invalid_recovery_ai_snapshot(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo)
    scratch = tmp_path / "scratch"
    missing = tmp_path / "missing.json"
    with pytest.raises(IsolatedGoalRuntimeError, match="canonical_recovery_ai_state_unreadable"):
        isolated_goal_runtime_worker_factory(
            repo_root=repo, scratch_root=scratch, recovery_ai_state_path=missing,
        )
    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"schema_version": 2, "tasks": {}}', encoding="utf-8")
    with pytest.raises(IsolatedGoalRuntimeError, match="canonical_recovery_ai_state_invalid"):
        isolated_goal_runtime_worker_factory(
            repo_root=repo, scratch_root=scratch, recovery_ai_state_path=invalid,
        )


def test_isolated_worker_rejects_out_of_scope_changes_and_cleans_worktree(tmp_path, monkeypatch):
    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    seen = []

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            self.root = Path(kwargs["root"])
            seen.append(self.root)
        def run_claimed_task(self, **kwargs):
            (self.root / "README.md").write_text("out of scope")
            return {"task_id": "one"}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    recovery = tmp_path / "canonical-recovery.json"
    recovery.write_text(
        '{"schema_version": 1, "tasks": {}, "checkpoint": null}\n', encoding="utf-8"
    )
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, recovery_ai_state_path=recovery
    )
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    with pytest.raises(IsolatedGoalRuntimeError, match="scope_violation"):
        worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert len(seen) == 1 and not seen[0].exists()
    assert git(repo, "rev-parse", "HEAD") == base
