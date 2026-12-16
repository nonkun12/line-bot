from __future__ import annotations

import subprocess

import pytest

from core.isolated_worktree import WorktreeExecutionContext
from core.multi_agent import AgentResult, AgentRole, AgentTask
from core.worktree_executor import WorktreeBoundExecutor, WorktreeExecutorError


def _git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _worktree(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_init = subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "tests@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "core").mkdir()
    (repo / "core" / "seed.py").write_text("SEED = True\n", encoding="utf-8")
    _git(repo, "add", "core/seed.py")
    _git(repo, "commit", "-m", "seed")
    base = _git(repo, "rev-parse", "HEAD")
    worktree = tmp_path / "worker"
    _git(repo, "worktree", "add", "--detach", str(worktree), base)
    return repo, worktree, base


def _task(task_id="task-1"):
    return AgentTask(task_id, AgentRole.IMPLEMENTER, "bounded task")


def _context(worktree, base, task_id="task-1", allowed=("core",)):
    return WorktreeExecutionContext(
        run_id="run-1",
        task_id=task_id,
        base_sha=base,
        worktree_path=str(worktree),
        allowed_paths=allowed,
    )


class WritingExecutor:
    def __init__(self, context, relative_path="core/result.py"):
        self.context = context
        self.relative_path = relative_path

    def execute(self, task):
        target = __import__("pathlib").Path(self.context.worktree_path) / self.relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("RESULT = True\n", encoding="utf-8")
        return AgentResult(task.task_id, True, "written")


def test_worktree_executor_binds_fresh_executor_to_exact_context(tmp_path):
    _, worktree, base = _worktree(tmp_path)
    contexts = []
    context = _context(worktree, base)

    def factory(received):
        contexts.append(received)
        return WritingExecutor(received)

    result = WorktreeBoundExecutor(context, factory).execute(_task())

    assert result.success
    assert contexts == [context]
    assert (worktree / "core" / "result.py").is_file()
    assert _git(worktree, "rev-parse", "HEAD") == base


def test_worktree_executor_rejects_task_identity_mismatch_before_factory(tmp_path):
    _, worktree, base = _worktree(tmp_path)
    called = []
    executor = WorktreeBoundExecutor(_context(worktree, base), lambda ctx: called.append(ctx))
    with pytest.raises(WorktreeExecutorError, match="task_identity_mismatch"):
        executor.execute(_task("other"))
    assert called == []


def test_worktree_executor_rejects_stale_base_before_factory(tmp_path):
    _, worktree, base = _worktree(tmp_path)
    _git(worktree, "config", "user.email", "tests@example.invalid")
    _git(worktree, "config", "user.name", "Test")
    (worktree / "core" / "seed.py").write_text("SEED = False\n", encoding="utf-8")
    _git(worktree, "commit", "-am", "move head")
    called = []
    executor = WorktreeBoundExecutor(_context(worktree, base), lambda ctx: called.append(ctx))
    with pytest.raises(WorktreeExecutorError, match="base_sha_mismatch"):
        executor.execute(_task())
    assert called == []


def test_worktree_executor_rejects_out_of_scope_changes(tmp_path):
    _, worktree, base = _worktree(tmp_path)
    context = _context(worktree, base, allowed=("core/allowed.py",))
    executor = WorktreeBoundExecutor(
        context,
        lambda ctx: WritingExecutor(ctx, "tests/outside.py"),
    )
    with pytest.raises(WorktreeExecutorError, match="scope_violation"):
        executor.execute(_task())


def test_worktree_executor_rejects_worker_commit(tmp_path):
    _, worktree, base = _worktree(tmp_path)

    class CommittingExecutor:
        def execute(self, task):
            (worktree / "core" / "new.py").write_text("VALUE = 1\n", encoding="utf-8")
            _git(worktree, "add", "core/new.py")
            _git(worktree, "config", "user.email", "tests@example.invalid")
            _git(worktree, "config", "user.name", "Test")
            _git(worktree, "commit", "-m", "unexpected")
            return AgentResult(task.task_id, True, "committed")

    executor = WorktreeBoundExecutor(_context(worktree, base), lambda ctx: CommittingExecutor())
    with pytest.raises(WorktreeExecutorError, match="head_moved"):
        executor.execute(_task())


def test_worktree_executor_rejects_invalid_factory_result(tmp_path):
    _, worktree, base = _worktree(tmp_path)
    executor = WorktreeBoundExecutor(_context(worktree, base), lambda ctx: object())
    with pytest.raises(WorktreeExecutorError, match="executor_invalid"):
        executor.execute(_task())



def test_router_dispatches_each_task_to_its_own_worktree_once(tmp_path):
    from core.worktree_executor import WorktreeExecutorRouter

    _, worktree_a, base = _worktree(tmp_path / "a")
    _, worktree_b, base_b = _worktree(tmp_path / "b")
    seen = []
    context_a = _context(worktree_a, base, task_id="a")
    context_b = _context(worktree_b, base_b, task_id="b")

    def factory(context):
        seen.append(context.task_id)
        return WritingExecutor(context, f"core/{context.task_id}.py")

    router = WorktreeExecutorRouter((
        WorktreeBoundExecutor(context_a, factory),
        WorktreeBoundExecutor(context_b, factory),
    ))
    assert router.task_ids == frozenset({"a", "b"})
    assert router.execute(_task("a")).success
    assert router.execute(_task("b")).success
    assert seen == ["a", "b"]
    assert (worktree_a / "core/a.py").is_file()
    assert (worktree_b / "core/b.py").is_file()


def test_router_rejects_duplicate_task_or_worktree_bindings(tmp_path):
    from core.worktree_executor import WorktreeExecutorRouter

    _, worktree, base = _worktree(tmp_path)
    context = _context(worktree, base, task_id="a")
    executor = WorktreeBoundExecutor(context, lambda ctx: WritingExecutor(ctx))
    with pytest.raises(WorktreeExecutorError, match="duplicate_task"):
        WorktreeExecutorRouter((executor, executor))

    other_context = _context(worktree, base, task_id="b")
    other = WorktreeBoundExecutor(other_context, lambda ctx: WritingExecutor(ctx))
    with pytest.raises(WorktreeExecutorError, match="duplicate_worktree"):
        WorktreeExecutorRouter((executor, other))


def test_router_consumes_context_even_when_worker_fails(tmp_path):
    from core.worktree_executor import WorktreeExecutorRouter

    _, worktree, base = _worktree(tmp_path)

    class FailingExecutor:
        def execute(self, task):
            raise RuntimeError("worker failed")

    router = WorktreeExecutorRouter((
        WorktreeBoundExecutor(_context(worktree, base), lambda ctx: FailingExecutor()),
    ))
    with pytest.raises(RuntimeError, match="worker failed"):
        router.execute(_task())
    with pytest.raises(WorktreeExecutorError, match="already_consumed"):
        router.execute(_task())


def test_router_rejects_unknown_task_without_fallback(tmp_path):
    from core.worktree_executor import WorktreeExecutorRouter

    _, worktree, base = _worktree(tmp_path)
    router = WorktreeExecutorRouter((
        WorktreeBoundExecutor(_context(worktree, base), lambda ctx: WritingExecutor(ctx)),
    ))
    with pytest.raises(WorktreeExecutorError, match="unknown_task"):
        router.execute(_task("unassigned"))
