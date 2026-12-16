from __future__ import annotations

import pytest

from core.multi_agent import AgentRole, AgentTask
from core.isolated_worktree import (
    WorktreeAssignment,
    WorktreeExecutionContext,
    validate_isolated_worktree_assignments,
)

BASE = "a" * 40


def task(task_id: str) -> AgentTask:
    return AgentTask(task_id, AgentRole.IMPLEMENTER, f"work on {task_id}")


def assignment(task_id: str, path: str, scope: tuple[str, ...]) -> WorktreeAssignment:
    return WorktreeAssignment(task_id, path, f"worker/{task_id}", BASE, scope)


def test_accepts_two_tasks_with_distinct_worktrees_and_disjoint_scopes() -> None:
    tasks = [task("a"), task("b")]
    assignments = [
        assignment("a", "/tmp/wt-a", ("core/a.py",)),
        assignment("b", "/tmp/wt-b", ("tests/b.py",)),
    ]
    result = validate_isolated_worktree_assignments(
        tasks, assignments, expected_base_sha=BASE
    )
    assert [item.task_id for item in result] == ["a", "b"]


def test_rejects_reused_worktree() -> None:
    with pytest.raises(ValueError, match="worktree path reused"):
        validate_isolated_worktree_assignments(
            [task("a"), task("b")],
            [
                assignment("a", "/tmp/shared", ("core/a.py",)),
                assignment("b", "/tmp/shared", ("tests/b.py",)),
            ],
            expected_base_sha=BASE,
        )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("src/shared.py", "src/shared.py"),
        ("src", "src/child.py"),
        ("src/child.py", "src"),
    ],
)
def test_rejects_overlapping_path_scopes(left: str, right: str) -> None:
    with pytest.raises(ValueError, match="overlapping allowed paths"):
        validate_isolated_worktree_assignments(
            [task("a"), task("b")],
            [
                assignment("a", "/tmp/wt-a", (left,)),
                assignment("b", "/tmp/wt-b", (right,)),
            ],
            expected_base_sha=BASE,
        )


def test_rejects_base_sha_mismatch() -> None:
    bad = WorktreeAssignment("a", "/tmp/wt-a", "worker/a", "b" * 40, ("core/a.py",))
    with pytest.raises(ValueError, match="base SHA mismatch"):
        validate_isolated_worktree_assignments([task("a")], [bad], expected_base_sha=BASE)


def test_rejects_missing_or_foreign_assignment() -> None:
    with pytest.raises(ValueError, match="assignment mismatch"):
        validate_isolated_worktree_assignments(
            [task("a")],
            [assignment("foreign", "/tmp/wt-x", ("core/x.py",))],
            expected_base_sha=BASE,
        )


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "../secret", "src/../../secret", "", "src/./secret", "src//secret", r"src\\secret"],
)
def test_rejects_unsafe_path_scope(path: str) -> None:
    with pytest.raises(ValueError, match="unsafe allowed path|allowed paths"):
        validate_isolated_worktree_assignments(
            [task("a")],
            [assignment("a", "/tmp/wt-a", (path,))],
            expected_base_sha=BASE,
        )


def test_worktree_execution_context_is_immutable_and_normalizes_scope() -> None:
    context = WorktreeExecutionContext(
        "run-1", "task-a", BASE, "/tmp/wt-a", ("core/a.py",)
    )
    assert context.allowed_paths == ("core/a.py",)
    with pytest.raises((AttributeError, TypeError)):
        context.task_id = "other"


@pytest.mark.parametrize(
    ("worktree_path", "allowed_paths"),
    [
        ("relative/wt", ("core/a.py",)),
        (r"/tmp/wt\\escape", ("core/a.py",)),
        ("/tmp/wt\\x00bad", ("core/a.py",)),
        ("/tmp/wt/../escape", ("core/a.py",)),
        ("/tmp/wt", ("../secret",)),
        ("/tmp/wt", ()),
        ("/tmp/wt", ("core/a.py", "core/a.py")),
    ],
)
def test_worktree_execution_context_rejects_unsafe_metadata(worktree_path, allowed_paths) -> None:
    with pytest.raises(ValueError):
        WorktreeExecutionContext("run-1", "task-a", BASE, worktree_path, allowed_paths)
