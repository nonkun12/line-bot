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
    if "\\\\" in path or "\\x00" in path or path.startswith("/"):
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
