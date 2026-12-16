from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from core.isolated_worktree import WorktreeAssignment
from core.multi_agent import AgentRole, AgentTask
from core.parallel_worktree_trial import run_parallel_worktree_trial


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_init = subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "trial@example.invalid")
    _git(repo, "config", "user.name", "Trial")
    (repo / "README.md").write_text("base\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _task(task_id: str) -> AgentTask:
    return AgentTask(task_id, AgentRole.IMPLEMENTER, "write isolated trial output")


def _assignments(root: Path, base: str) -> list[WorktreeAssignment]:
    return [
        WorktreeAssignment("a", str(root / "wt-a"), "trial/a", base, ("out/a.txt",)),
        WorktreeAssignment("b", str(root / "wt-b"), "trial/b", base, ("out/b.txt",)),
        WorktreeAssignment("c", str(root / "wt-c"), "trial/c", base, ("out/c.txt",)),
    ]


def test_three_worktrees_overlap_and_failure_is_isolated(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    root = tmp_path / "workers"
    barrier = threading.Barrier(3, timeout=10)
    observed: set[str] = set()
    lock = threading.Lock()

    def worker(task: AgentTask, worktree: Path) -> None:
        assert _git(worktree, "rev-parse", "HEAD") == base
        with lock:
            observed.add(str(worktree))
        barrier.wait()
        target = worktree / "out" / f"{task.task_id}.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(task.task_id)
        if task.task_id == "b":
            raise RuntimeError("injected worker failure")

    before = _git(repo, "rev-parse", "HEAD")
    results = run_parallel_worktree_trial(
        str(repo), [_task(x) for x in "abc"], _assignments(root, base),
        expected_base_sha=base, run_id="canary-001", worker=worker, max_workers=3,
    )
    assert len(observed) == 3
    assert {result.status for result in results} == {"PASS", "FAIL"}
    assert next(result for result in results if result.task_id == "b").error.endswith("injected worker failure")
    assert all(result.base_sha == base and result.run_id == "canary-001" for result in results)
    assert _git(repo, "rev-parse", "HEAD") == before
    assert not any((root / name).exists() for name in ("wt-a", "wt-b", "wt-c"))
    assert not _git(repo, "worktree", "list").count(str(root / "wt-a"))


def test_rejects_nested_worktree_roots_before_creation(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    assignments = _assignments(tmp_path / "nested", base)
    assignments[1] = WorktreeAssignment("b", str(tmp_path / "nested" / "wt-a" / "child"), "trial/b", base, ("out/b.txt",))
    try:
        run_parallel_worktree_trial(
            str(repo), [_task(x) for x in "abc"], assignments,
            expected_base_sha=base, run_id="nested", worker=lambda *_: None,
        )
    except ValueError as exc:
        assert "nested worktree" in str(exc)
    else:
        raise AssertionError("nested worktree roots were accepted")


def test_rejects_out_of_scope_changes_and_keeps_failure_evidence(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    def worker(task: AgentTask, worktree: Path) -> None:
        (worktree / "unexpected.txt").write_text("not allowed")
    results = run_parallel_worktree_trial(
        str(repo), [_task("a")],
        [WorktreeAssignment("a", str(tmp_path / "wt-a"), "trial/a", base, ("out/a.txt",))],
        expected_base_sha=base, run_id="scope", worker=worker, max_workers=1,
    )
    assert results[0].status == "FAIL"
    assert "out-of-scope" in results[0].error
    assert results[0].changed_files == ("unexpected.txt",)
