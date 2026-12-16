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


class LeaseBoundWorktreeExecutor:
    """Require a live durable multi-lease binding both before and after execution.

    A postflight lease loss quarantines the produced result by raising instead
    of returning it. This adapter never completes, fails, or renews a lease.
    """

    def __init__(
        self,
        context: WorktreeExecutionContext,
        *,
        lease_id: str,
        owner: str,
        store,
        executor_factory: ExecutorFactory,
        clock: Callable | None = None,
    ) -> None:
        from datetime import datetime, timezone

        if not isinstance(context, WorktreeExecutionContext):
            raise WorktreeExecutorError("worktree_context_required")
        if not isinstance(lease_id, str) or len(lease_id) != 64:
            raise WorktreeExecutorError("lease_id_invalid")
        if not isinstance(owner, str) or not owner.strip():
            raise WorktreeExecutorError("lease_owner_required")
        if not callable(getattr(store, "snapshot", None)):
            raise WorktreeExecutorError("lease_store_required")
        if not callable(executor_factory):
            raise WorktreeExecutorError("executor_factory_required")
        self._context = context
        self._lease_id = lease_id
        self._owner = owner
        self._store = store
        self._executor_factory = executor_factory
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _verify_live_lease(self) -> None:
        from datetime import datetime, timezone
        from scripts.orca_multi_lease_queue import MultiLeaseError, _parse

        try:
            state = self._store.snapshot()
            if state.get("global_hold") or state.get("emergency_stop"):
                raise WorktreeExecutorError("lease_execution_safety_hold")
            lease = state.get("leases", {}).get(self._lease_id)
            if not isinstance(lease, dict):
                raise WorktreeExecutorError("lease_not_active")
            context = self._context
            expected = {
                "lease_id": self._lease_id,
                "owner": self._owner,
                "run_id": context.run_id,
                "task_id": context.task_id,
                "base_sha": context.base_sha,
            }
            if any(lease.get(key) != value for key, value in expected.items()):
                raise WorktreeExecutorError("lease_context_binding_mismatch")
            task = next(
                (item for item in state.get("tasks", [])
                 if item.get("task_id") == context.task_id),
                None,
            )
            if (
                task is None
                or task.get("status") != "leased"
                or task.get("active_lease_id") != self._lease_id
                or task.get("base_sha") != context.base_sha
            ):
                raise WorktreeExecutorError("lease_task_binding_mismatch")
            now = self._clock()
            if not isinstance(now, datetime) or now.tzinfo is None:
                raise WorktreeExecutorError("lease_clock_must_be_timezone_aware")
            if _parse(lease.get("expires_at")) <= now.astimezone(timezone.utc):
                raise WorktreeExecutorError("lease_expired")
        except WorktreeExecutorError:
            raise
        except Exception as exc:
            raise WorktreeExecutorError(
                f"lease_verification_failed:{type(exc).__name__}"
            ) from None

    @property
    def context(self) -> WorktreeExecutionContext:
        return self._context

    def execute(self, task: AgentTask) -> AgentResult:
        if not isinstance(task, AgentTask) or task.task_id != self._context.task_id:
            raise WorktreeExecutorError("worktree_task_identity_mismatch")
        self._verify_live_lease()
        bound = WorktreeBoundExecutor(self._context, self._executor_factory)
        result = bound.execute(task)
        try:
            self._verify_live_lease()
        except WorktreeExecutorError as exc:
            raise WorktreeExecutorError(
                "lease_lost_after_execution:" + str(exc)
            ) from None
        return result


class LeaseBoundWorktreeRouter:
    """One-shot router that accepts only durable-lease-bound worktree executors."""

    def __init__(self, executors: tuple[LeaseBoundWorktreeExecutor, ...]) -> None:
        import threading

        if not isinstance(executors, tuple) or not executors:
            raise WorktreeExecutorError("lease_worktree_router_requires_executor_tuple")
        if len(executors) > 3:
            raise WorktreeExecutorError("lease_worktree_router_max_three_workers")
        by_task: dict[str, LeaseBoundWorktreeExecutor] = {}
        paths: set[str] = set()
        for executor in executors:
            if not isinstance(executor, LeaseBoundWorktreeExecutor):
                raise WorktreeExecutorError("lease_worktree_router_requires_live_lease_executor")
            context = executor.context
            if context.task_id in by_task:
                raise WorktreeExecutorError("lease_worktree_router_duplicate_task")
            path = str(Path(context.worktree_path).resolve())
            if path in paths:
                raise WorktreeExecutorError("lease_worktree_router_duplicate_worktree")
            by_task[context.task_id] = executor
            paths.add(path)
        self._by_task = by_task
        self._consumed: set[str] = set()
        self._lock = threading.Lock()

    @property
    def task_ids(self) -> frozenset[str]:
        return frozenset(self._by_task)

    def execute(self, task: AgentTask) -> AgentResult:
        if not isinstance(task, AgentTask):
            raise WorktreeExecutorError("lease_worktree_router_task_required")
        with self._lock:
            executor = self._by_task.get(task.task_id)
            if executor is None:
                raise WorktreeExecutorError("lease_worktree_router_unknown_task")
            if task.task_id in self._consumed:
                raise WorktreeExecutorError("lease_worktree_router_context_already_consumed")
            self._consumed.add(task.task_id)
        return executor.execute(task)
