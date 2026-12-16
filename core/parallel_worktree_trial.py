"""Bounded, isolated git-worktree canary runner.

This is a trusted-callback trial harness, not an OS sandbox or merge mechanism.
It never pushes, merges, deploys, or changes the caller's current checkout.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from typing import Callable, Sequence

from .isolated_worktree import (
    WorktreeAssignment,
    validate_isolated_worktree_assignments,
)
from .multi_agent import AgentTask

_BRANCH_BAD = re.compile(r"[\\\\~^:?*\\[\\] ]")


@dataclass(frozen=True)
class WorktreeTrialResult:
    task_id: str
    run_id: str
    base_sha: str
    worktree_path: str
    branch: str
    status: str
    changed_files: tuple[str, ...] = ()
    error: str = ""


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return completed.stdout.strip()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _within_scope(path: str, scopes: tuple[str, ...]) -> bool:
    return any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in scopes)


def run_parallel_worktree_trial(
    repo_path: str,
    tasks: Sequence[AgentTask],
    assignments: Sequence[WorktreeAssignment],
    *,
    expected_base_sha: str,
    run_id: str,
    worker: Callable[[AgentTask, Path], object],
    max_workers: int = 3,
) -> tuple[WorktreeTrialResult, ...]:
    """Run up to three trusted callbacks concurrently in separate worktrees.

    Every worker is checked for a pinned HEAD and scoped tracked/untracked diffs.
    A worker failure is isolated in its own result; other futures are collected.
    Worktrees and temporary branches are removed before returning.
    """
    if not run_id or not run_id.strip():
        raise ValueError("run_id is required")
    if not 1 <= max_workers <= 3:
        raise ValueError("max_workers must be between 1 and 3")
    ordered = validate_isolated_worktree_assignments(
        tasks, assignments, expected_base_sha=expected_base_sha
    )
    repo = Path(repo_path).resolve(strict=True)
    if not (repo / ".git").exists():
        raise ValueError("repo_path must be a git checkout")
    actual_head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "cat-file", "-e", expected_base_sha + "^{commit}")
    task_by_id = {task.task_id: task for task in tasks}
    paths: list[Path] = []
    for item in ordered:
        raw = Path(item.worktree_path)
        if not raw.is_absolute():
            raise ValueError("worktree paths must be absolute")
        if raw.is_symlink():
            raise ValueError(f"worktree target must not be a symlink: {raw}")
        path = raw.resolve(strict=False)
        if path.exists():
            raise ValueError(f"worktree target already exists: {path}")
        if _inside(path, repo) or _inside(repo, path):
            raise ValueError(f"worktree path overlaps repository checkout: {path}")
        if _BRANCH_BAD.search(item.branch) or item.branch.startswith("-") or item.branch.endswith(("/", ".")) or ".." in item.branch or "@{" in item.branch:
            raise ValueError(f"unsafe branch name: {item.branch!r}")
        _git(repo, "check-ref-format", "--branch", item.branch)
        for previous in paths:
            if _inside(path, previous) or _inside(previous, path):
                raise ValueError("nested worktree paths are not allowed")
        paths.append(path)

    created: list[WorktreeAssignment] = []
    results: dict[str, WorktreeTrialResult] = {}
    try:
        for item, path in zip(ordered, paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            _git(repo, "worktree", "add", "--detach", str(path), expected_base_sha)
            created.append(item)
            pinned = _git(path, "rev-parse", "HEAD")
            if pinned != expected_base_sha:
                raise RuntimeError(f"worktree base mismatch for {item.task_id}")
            # A unique branch is reserved as metadata; the canary intentionally
            # stays detached so workers cannot advance shared refs.
        def execute(item: WorktreeAssignment) -> WorktreeTrialResult:
            task = task_by_id[item.task_id]
            path = Path(item.worktree_path).resolve(strict=True)
            try:
                worker(task, path)
                head = _git(path, "rev-parse", "HEAD")
                if head != expected_base_sha:
                    raise RuntimeError("worker moved HEAD; commits are not accepted in canary")
                changed = set(filter(None, _git(path, "diff", "--name-only", "HEAD").splitlines()))
                changed.update(filter(None, _git(path, "ls-files", "--others", "--exclude-standard").splitlines()))
                files = tuple(sorted(changed))
                outside = [name for name in files if not _within_scope(name, item.allowed_paths)]
                if outside:
                    raise RuntimeError("out-of-scope changes: " + ", ".join(outside))
                return WorktreeTrialResult(item.task_id, run_id, expected_base_sha, str(path), item.branch, "PASS", files)
            except Exception as exc:
                try:
                    changed = set(filter(None, _git(path, "diff", "--name-only", "HEAD").splitlines()))
                    changed.update(filter(None, _git(path, "ls-files", "--others", "--exclude-standard").splitlines()))
                    files = tuple(sorted(changed))
                except Exception:
                    files = ()
                return WorktreeTrialResult(item.task_id, run_id, expected_base_sha, str(path), item.branch, "FAIL", files, f"{type(exc).__name__}: {exc}")

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="worktree-trial") as pool:
            futures = {pool.submit(execute, item): item.task_id for item in ordered}
            for future in as_completed(futures):
                task_id = futures[future]
                try:
                    results[task_id] = future.result()
                except Exception as exc:
                    item = next(x for x in ordered if x.task_id == task_id)
                    results[task_id] = WorktreeTrialResult(task_id, run_id, expected_base_sha, item.worktree_path, item.branch, "FAIL", error=f"{type(exc).__name__}: {exc}")
    finally:
        cleanup_errors: dict[str, str] = {}
        for item in reversed(created):
            path = Path(item.worktree_path).resolve(strict=False)
            try:
                _git(repo, "worktree", "remove", "--force", str(path))
            except Exception as exc:
                cleanup_errors[item.task_id] = f"worktree cleanup failed: {exc}"
        for item in created:
            if item.task_id in cleanup_errors:
                prior = results.get(item.task_id)
                results[item.task_id] = WorktreeTrialResult(
                    item.task_id, run_id, expected_base_sha, item.worktree_path,
                    item.branch, "HOLD", prior.changed_files if prior else (),
                    cleanup_errors[item.task_id],
                )
        if _git(repo, "rev-parse", "HEAD") != actual_head:
            raise RuntimeError("caller checkout HEAD changed during worktree trial")
    return tuple(results[item.task_id] for item in ordered)
