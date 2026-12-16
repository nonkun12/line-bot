"""Task-scoped executor binding for verified isolated Git worktrees.

The adapter creates one executor per immutable worktree context, verifies the
worktree identity before execution, and rejects commits or out-of-scope changes.
It does not create leases, merge branches, push, or deploy.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Callable, Protocol

from .isolated_worktree import WorktreeExecutionContext
from .multi_agent import AgentResult, AgentTask


class WorktreeExecutorError(RuntimeError):
    """Fail-closed rejection at the worktree execution boundary."""


class TaskExecutor(Protocol):
    def execute(self, task: AgentTask) -> AgentResult:
        ...


ExecutorFactory = Callable[[WorktreeExecutionContext], TaskExecutor]


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return completed.stdout.strip()


def _within_scope(path: str, allowed_paths: tuple[str, ...]) -> bool:
    return any(
        path == scope or path.startswith(scope.rstrip("/") + "/")
        for scope in allowed_paths
    )


class WorktreeBoundExecutor:
    """Instantiate and run a task executor only inside its assigned worktree.

    The factory must return an executor configured against the supplied
    context.worktree_path (for OpenCode, use that path as repo_root). A fresh
    executor is constructed for each task; shared repo-root clients are not
    accepted by this boundary.
    """

    def __init__(
        self,
        context: WorktreeExecutionContext,
        executor_factory: ExecutorFactory,
    ) -> None:
        if not isinstance(context, WorktreeExecutionContext):
            raise WorktreeExecutorError("worktree_context_required")
        if not callable(executor_factory):
            raise WorktreeExecutorError("executor_factory_required")
        self._context = context
        self._executor_factory = executor_factory

    @property
    def context(self) -> WorktreeExecutionContext:
        return self._context

    def _verified_root(self, task: AgentTask) -> Path:
        context = self._context
        if task.task_id != context.task_id:
            raise WorktreeExecutorError("worktree_task_identity_mismatch")
        raw = Path(context.worktree_path)
        if raw.is_symlink():
            raise WorktreeExecutorError("worktree_path_symlink_rejected")
        try:
            root = raw.resolve(strict=True)
            if not root.is_dir():
                raise WorktreeExecutorError("worktree_path_not_directory")
            top = Path(_git(root, "rev-parse", "--show-toplevel")).resolve(strict=True)
            if top != root:
                raise WorktreeExecutorError("worktree_root_mismatch")
            if _git(root, "rev-parse", "--is-inside-work-tree") != "true":
                raise WorktreeExecutorError("worktree_git_checkout_required")
            if _git(root, "rev-parse", "HEAD") != context.base_sha:
                raise WorktreeExecutorError("worktree_base_sha_mismatch")
        except WorktreeExecutorError:
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeExecutorError(
                f"worktree_preflight_{type(exc).__name__}"
            ) from None
        return root

    def execute(self, task: AgentTask) -> AgentResult:
        root = self._verified_root(task)
        executor = self._executor_factory(self._context)
        if executor is None or not callable(getattr(executor, "execute", None)):
            raise WorktreeExecutorError("worktree_executor_invalid")
        result = executor.execute(task)
        if not isinstance(result, AgentResult) or result.task_id != task.task_id:
            raise WorktreeExecutorError("worktree_executor_result_invalid")

        try:
            if _git(root, "rev-parse", "HEAD") != self._context.base_sha:
                raise WorktreeExecutorError("worktree_head_moved")
            changed = set(filter(None, _git(root, "diff", "--name-only", self._context.base_sha).splitlines()))
            changed.update(
                filter(None, _git(root, "ls-files", "--others", "--exclude-standard").splitlines())
            )
        except WorktreeExecutorError:
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeExecutorError(
                f"worktree_postflight_{type(exc).__name__}"
            ) from None
        outside = sorted(path for path in changed if not _within_scope(path, self._context.allowed_paths))
        if outside:
            raise WorktreeExecutorError("worktree_scope_violation:" + outside[0])
        return result


class WorktreeExecutorRouter:
    """One-shot task router for a prevalidated set of isolated worktrees.

    Each task ID is bound to exactly one WorktreeBoundExecutor. A binding is
    consumed before execution (including failed execution), so retries require
    a newly provisioned context and executor. This is an in-memory routing
    boundary, not a durable lease or a substitute for queue-level CAS.
    """

    def __init__(self, executors: tuple[WorktreeBoundExecutor, ...]) -> None:
        import threading

        if not isinstance(executors, tuple) or not executors:
            raise WorktreeExecutorError("worktree_router_requires_executor_tuple")
        by_task: dict[str, WorktreeBoundExecutor] = {}
        worktree_paths: set[str] = set()
        for executor in executors:
            if not isinstance(executor, WorktreeBoundExecutor):
                raise WorktreeExecutorError("worktree_router_invalid_executor")
            context = executor.context
            if context.task_id in by_task:
                raise WorktreeExecutorError("worktree_router_duplicate_task")
            path = context.worktree_path.rstrip("/")
            if path in worktree_paths:
                raise WorktreeExecutorError("worktree_router_duplicate_worktree")
            by_task[context.task_id] = executor
            worktree_paths.add(path)
        self._by_task = by_task
        self._consumed: set[str] = set()
        self._lock = threading.Lock()

    @property
    def task_ids(self) -> frozenset[str]:
        return frozenset(self._by_task)

    def execute(self, task: AgentTask) -> AgentResult:
        if not isinstance(task, AgentTask):
            raise WorktreeExecutorError("worktree_router_task_required")
        with self._lock:
            executor = self._by_task.get(task.task_id)
            if executor is None:
                raise WorktreeExecutorError("worktree_router_unknown_task")
            if task.task_id in self._consumed:
                raise WorktreeExecutorError("worktree_router_context_already_consumed")
            self._consumed.add(task.task_id)
        return executor.execute(task)
