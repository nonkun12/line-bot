"""Fail-closed contract for assigning parallel tasks to isolated git worktrees.

This module validates assignments only; it does not create worktrees, execute
agents, merge branches, or grant repository mutation authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from typing import Sequence

from .multi_agent import AgentTask

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class WorktreeAssignment:
    task_id: str
    worktree_path: str
    branch: str
    base_sha: str
    allowed_paths: tuple[str, ...]


def _normalise_scope(path: str) -> str:
    if not isinstance(path, str) or not path or path.strip() != path:
        raise ValueError("allowed paths must be non-empty relative paths")
    if "\\" in path or "\x00" in path or path.startswith("/"):
        raise ValueError(f"unsafe allowed path: {path!r}")
    raw_parts = path.split("/")
    if any(part in ("", ".", "..") for part in raw_parts):
        raise ValueError(f"unsafe allowed path: {path!r}")
    candidate = PurePosixPath(path)
    if candidate.is_absolute():
        raise ValueError(f"unsafe allowed path: {path!r}")
    return candidate.as_posix()


def _scopes_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


@dataclass(frozen=True)
class WorktreeExecutionContext:
    """Immutable task-scoped identity passed to a worktree-aware executor.

    This is metadata, not an execution grant. The executor must independently
    verify that the directory is the assigned worktree and enforce the scope.
    """
    run_id: str
    task_id: str
    base_sha: str
    worktree_path: str
    allowed_paths: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip() or len(self.run_id) > 128:
            raise ValueError("run_id must be a non-empty string <= 128 characters")
        if not isinstance(self.task_id, str) or not self.task_id.strip() or len(self.task_id) > 200:
            raise ValueError("task_id must be a non-empty string <= 200 characters")
        if not isinstance(self.base_sha, str) or not _SHA_RE.fullmatch(self.base_sha):
            raise ValueError("base_sha must be a full 40-character commit SHA")
        if (
            not isinstance(self.worktree_path, str)
            or not self.worktree_path.startswith("/")
            or "\\" in self.worktree_path
            or "\x00" in self.worktree_path
            or any(part in {"", ".", ".."} for part in self.worktree_path.split("/")[1:])
        ):
            raise ValueError("worktree_path must be a normalized absolute path")
        if not isinstance(self.allowed_paths, tuple) or not self.allowed_paths:
            raise ValueError("allowed_paths must be a non-empty tuple")
        normalized = tuple(_normalise_scope(path) for path in self.allowed_paths)
        if len(normalized) != len(set(normalized)):
            raise ValueError("allowed_paths must not contain duplicates")
        object.__setattr__(self, "allowed_paths", normalized)


def validate_isolated_worktree_assignments(
    tasks: Sequence[AgentTask],
    assignments: Sequence[WorktreeAssignment],
    *,
    expected_base_sha: str,
) -> tuple[WorktreeAssignment, ...]:
    """Validate one unique, disjoint worktree and path scope per task.

    The caller must still create and inspect the worktrees and verify the
    actual diff after execution. Passing this contract is not execution approval.
    """
    if not _SHA_RE.fullmatch(expected_base_sha or ""):
        raise ValueError("expected_base_sha must be a full 40-character commit SHA")
    task_ids = [task.task_id for task in tasks]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("duplicate task_id in task plan")
    by_task: dict[str, WorktreeAssignment] = {}
    for assignment in assignments:
        if assignment.task_id in by_task:
            raise ValueError(f"duplicate worktree assignment: {assignment.task_id}")
        by_task[assignment.task_id] = assignment
    if set(by_task) != set(task_ids):
        missing = sorted(set(task_ids) - set(by_task))
        extra = sorted(set(by_task) - set(task_ids))
        raise ValueError(f"assignment mismatch: missing={missing}, extra={extra}")

    ordered = tuple(by_task[task_id] for task_id in task_ids)
    worktrees: set[str] = set()
    branches: set[str] = set()
    scopes: list[tuple[str, str]] = []
    for item in ordered:
        if item.base_sha != expected_base_sha:
            raise ValueError(f"base SHA mismatch for task {item.task_id}")
        if not item.worktree_path or not item.worktree_path.startswith("/"):
            raise ValueError(f"worktree path must be absolute for task {item.task_id}")
        worktree = item.worktree_path.rstrip("/")
        if worktree in worktrees:
            raise ValueError(f"worktree path reused: {worktree}")
        worktrees.add(worktree)
        if not item.branch or item.branch in branches:
            raise ValueError(f"branch missing or reused for task {item.task_id}")
        branches.add(item.branch)
        if not item.allowed_paths:
            raise ValueError(f"empty allowed path scope for task {item.task_id}")
        normalised = tuple(_normalise_scope(path) for path in item.allowed_paths)
        if len(normalised) != len(set(normalised)):
            raise ValueError(f"duplicate allowed path for task {item.task_id}")
        for path in normalised:
            for other_task, other_path in scopes:
                if _scopes_overlap(path, other_path):
                    raise ValueError(
                        f"overlapping allowed paths: {item.task_id}:{path} "
                        f"conflicts with {other_task}:{other_path}"
                    )
            scopes.append((item.task_id, path))
    return ordered
