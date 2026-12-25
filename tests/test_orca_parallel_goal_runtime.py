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
    factory = isolated_goal_runtime_worker_factory(repo_root=repo, scratch_root=scratch)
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
    import hashlib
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
    factory = isolated_goal_runtime_worker_factory(repo_root=repo, scratch_root=scratch)
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    result = worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert result["task_id"] == "one"
    assert len(state_paths) == 1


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
    factory = isolated_goal_runtime_worker_factory(repo_root=repo, scratch_root=scratch)
    task = {"task_id": "one", "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
    with pytest.raises(IsolatedGoalRuntimeError, match="scope_violation"):
        worker.run_claimed_task(task=task, instruction="instruction", allowed_paths=["tests/"])
    assert len(seen) == 1 and not seen[0].exists()
    assert git(repo, "rev-parse", "HEAD") == base



def test_isolated_worker_receives_run_scoped_catalog_snapshot(tmp_path, monkeypatch):
    import json

    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    task_id = "recovery-child-run-scoped"
    instruction = "append one bounded regression test"
    allowed_paths = ["tests/test_example.py"]
    catalog = {"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": allowed_paths,
        "execution_approved": True,
    }]}
    seen = {}

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            seen["root"] = Path(kwargs["root"])
            seen["catalog_path"] = Path(kwargs["catalog_path"])

        def run_claimed_task(self, *, task, instruction, allowed_paths):
            catalog_path = seen["catalog_path"]
            assert catalog_path.is_file()
            assert catalog_path.is_relative_to(scratch)
            assert not catalog_path.is_relative_to(seen["root"])
            assert catalog_path.stat().st_mode & 0o777 == 0o400
            snapshot = json.loads(catalog_path.read_text(encoding="utf-8"))
            assert snapshot["tasks"] == catalog["tasks"]
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, catalog=catalog,
    )
    task = {"task_id": task_id, "base_sha": base}
    worker = factory(task, {"lease_id": "1" * 64}, instruction, allowed_paths)
    result = worker.run_claimed_task(
        task=task, instruction=instruction, allowed_paths=allowed_paths,
    )

    assert result["task_id"] == task_id
    assert not seen["catalog_path"].exists()
    assert not seen["root"].exists()
    assert git(repo, "rev-parse", "HEAD") == base


def test_isolated_recovery_worker_receives_only_its_own_signed_child_catalog(tmp_path, monkeypatch):
    import hashlib
    import json

    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    parent = {
        "id": "parent-test-task",
        "instruction": "run parent test",
        "allowed_paths": ["tests/test_parent.py"],
        "execution_approved": True,
        "repair_approved": False,
    }
    child_one = {
        **parent,
        "id": "parent-test-task-r123a1",
        "instruction": "run parent test\\n\\nRecovery lineage (verified evidence; not execution permission): parent_task_id=parent-test-task",
        "recovery_parent_task_id": "parent-test-task",
        "recovery_source_lease_id": "a" * 64,
        "recovery_source_evidence_sha256": "b" * 64,
        "recovery_decision_fingerprint": "c" * 64,
        "recovery_evidence_sha256": "d" * 64,
        "recovery_queue_revision": 9,
        "recovery_queue_ref_sha": "e" * 40,
        "recovery_requires_human_approval": True,
    }
    child_two = {
        **parent,
        "id": "other-parent-r123a1",
        "instruction": "run other test",
        "recovery_parent_task_id": "other-parent",
        "recovery_requires_human_approval": True,
    }
    catalog = {"tasks": [parent, child_one, child_two]}
    seen = {}

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            seen["root"] = Path(kwargs["root"])
            seen["catalog_path"] = Path(kwargs["catalog_path"])

        def run_claimed_task(self, *, task, instruction, allowed_paths):
            snapshot = json.loads(seen["catalog_path"].read_text(encoding="utf-8"))
            assert snapshot["tasks"] == [parent, child_one]
            assert child_two not in snapshot["tasks"]
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, catalog=catalog,
    )
    task = {
        "task_id": child_one["id"],
        "base_sha": base,
        "instruction_sha256": hashlib.sha256(child_one["instruction"].encode("utf-8")).hexdigest(),
        "allowed_paths": child_one["allowed_paths"],
        "approval": {"signature": "signed"},
    }
    worker = factory(task, {"lease_id": "1" * 64}, child_one["instruction"], child_one["allowed_paths"])
    result = worker.run_claimed_task(
        task=task, instruction=child_one["instruction"], allowed_paths=child_one["allowed_paths"],
    )

    assert result["task_id"] == child_one["id"]
    assert not seen["catalog_path"].exists()



def test_parallel_workers_serialize_shared_git_worktree_metadata(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import scripts.orca_goal_runtime_adapter as adapter

    repo = tmp_path / "repo"
    base = make_repo(repo)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    task_ids = ["parallel-one", "parallel-two", "parallel-three"]

    class FakeGoalRuntimeWorker:
        def __init__(self, **kwargs):
            self.root = Path(kwargs["root"])

        def run_claimed_task(self, *, task, instruction, allowed_paths):
            (self.root / "tests" / (task["task_id"] + ".txt")).write_text("isolated")
            return {"task_id": task["task_id"]}

    monkeypatch.setattr(adapter, "GoalRuntimeWorker", FakeGoalRuntimeWorker)
    factory = isolated_goal_runtime_worker_factory(
        repo_root=repo, scratch_root=scratch, catalog={"tasks": []},
    )

    def run(task_id):
        task = {"task_id": task_id, "base_sha": base}
        worker = factory(task, {"lease_id": "1" * 64}, "instruction", ["tests/"])
        return worker.run_claimed_task(
            task=task, instruction="instruction", allowed_paths=["tests/"],
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(run, task_ids))

    assert {row["task_id"] for row in results} == set(task_ids)
    assert all(row["changed_paths"] == [f"tests/{row['task_id']}.txt"] for row in results)
    assert git(repo, "rev-parse", "HEAD") == base
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
