"""Provision one disposable Git worktree per concurrently leased Goal Runtime worker."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable


class IsolatedGoalRuntimeError(RuntimeError):
    """A worker worktree could not be safely provisioned or verified."""


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True,
        check=False, timeout=30,
    )
    if completed.returncode:
        raise IsolatedGoalRuntimeError("git_" + (args[0] if args else "command") + "_failed")
    return completed.stdout.strip()


def _within_scope(path: str, allowed_paths: list[str]) -> bool:
    candidate = PurePosixPath(path)
    if candidate.is_absolute() or ".." in candidate.parts or "\\" in path:
        return False
    return any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in allowed_paths)


class _IsolatedGoalRuntimeWorker:
    def __init__(self, *, repo_root: Path, scratch_root: Path,
                 task: dict[str, Any], recovery_ai_state: dict[str, Any],
                 runner=None, current_sha=None):
        self.repo_root = repo_root
        self.scratch_root = scratch_root
        self.task = task
        self.recovery_ai_state = recovery_ai_state
        self.runner = runner
        self.current_sha = current_sha

    def run_claimed_task(self, *, task, instruction, allowed_paths):
        from scripts.orca_goal_runtime_adapter import GoalRuntimeWorker

        if task.get("task_id") != self.task.get("task_id"):
            raise IsolatedGoalRuntimeError("worker_task_identity_mismatch")
        base_sha = task.get("base_sha")
        if _git(self.repo_root, "rev-parse", "HEAD") != base_sha:
            raise IsolatedGoalRuntimeError("source_checkout_base_sha_mismatch")
        with tempfile.TemporaryDirectory(prefix="orca-worker-", dir=self.scratch_root) as temp:
            worktree = Path(temp) / "checkout"
            _git(self.repo_root, "worktree", "add", "--detach", str(worktree), base_sha)
            try:
                if worktree.is_symlink() or _git(worktree, "rev-parse", "--show-toplevel") != str(worktree):
                    raise IsolatedGoalRuntimeError("worker_worktree_root_invalid")
                state_path = Path(temp) / "runtime-state.json"
                # The Goal Runtime bridge reads this state before it claims any
                # task. Without an initialized file, read_json() converts the
                # missing file into ValueError and every isolated worker fails
                # before producing any evidence.
                state_path.write_text(
                    json.dumps({"completed": []}, sort_keys=True) + "\n", encoding="utf-8"
                )
                # GoalRuntimeWorker reads Recovery AI from the same directory as
                # runtime-state.json. Give every isolated worker its own copy of
                # the verified canonical snapshot; never share a mutable file
                # between concurrent workers or infer missing task records.
                recovery_path = Path(temp) / "recovery-ai-state.json"
                recovery_path.write_text(
                    json.dumps(self.recovery_ai_state, ensure_ascii=False, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                worker = GoalRuntimeWorker(
                    catalog_path=worktree / ".github/autonomous-loop-task-catalog.json",
                    state_path=state_path,
                    stop_file=Path(temp) / "stop",
                    goal_state_output=Path(temp) / "goal-state.json",
                    results_path=Path(temp) / "results.jsonl",
                    runner=self.runner, current_sha=self.current_sha, root=worktree,
                )
                receipt = worker.run_claimed_task(
                    task=task, instruction=instruction, allowed_paths=allowed_paths,
                )
                if not isinstance(receipt, dict):
                    raise IsolatedGoalRuntimeError("worker_receipt_shape_invalid")
                # Capture the exact per-worker Recovery AI snapshot before the
                # disposable worktree is removed. The orchestrator validates
                # identity and digest bindings before any durable write-back.
                local_recovery = json.loads(recovery_path.read_text(encoding="utf-8"))
                if (
                    not isinstance(local_recovery, dict)
                    or local_recovery.get("schema_version") != 1
                    or not isinstance(local_recovery.get("tasks"), dict)
                    or "checkpoint" not in local_recovery
                ):
                    raise IsolatedGoalRuntimeError("worker_recovery_state_invalid")
                receipt["_local_recovery_ai_state"] = local_recovery
                if _git(worktree, "rev-parse", "HEAD") != base_sha:
                    raise IsolatedGoalRuntimeError("worker_head_moved")
                untracked = set(filter(None, _git(
                    worktree, "ls-files", "--others", "--exclude-standard"
                ).splitlines()))
                changed = set(filter(None, _git(worktree, "diff", "--name-only", base_sha).splitlines()))
                changed.update(untracked)
                outside = sorted(path for path in changed if not _within_scope(path, allowed_paths))
                if outside:
                    raise IsolatedGoalRuntimeError("worker_scope_violation:" + outside[0])
                for changed_path in changed:
                    current = worktree
                    for part in PurePosixPath(changed_path).parts:
                        current = current / part
                        if current.is_symlink():
                            raise IsolatedGoalRuntimeError("worker_symlink_path_rejected")
                # Failed tasks retain their structured failure receipt only.
                # Never export a candidate patch from a failed worker.
                worker_result = receipt.get("result")
                if isinstance(worker_result, dict) and worker_result.get("status") in {"FAIL", "TIMEOUT"}:
                    return receipt
                # Preserve a bounded binary diff before deleting the disposable
                # worktree. Intent-to-add makes new files appear in git diff.
                if untracked:
                    add = subprocess.run(
                        ["git", "-C", str(worktree), "add", "-N", "--", *sorted(untracked)],
                        capture_output=True, check=False, timeout=30,
                    )
                    if add.returncode:
                        raise IsolatedGoalRuntimeError("worker_patch_stage_failed")
                diff = subprocess.run(
                    ["git", "-C", str(worktree), "diff", "--binary", "--no-ext-diff",
                     "--no-color", base_sha, "--"],
                    capture_output=True, check=False, timeout=30,
                )
                if diff.returncode:
                    raise IsolatedGoalRuntimeError("worker_patch_export_failed")
                if len(diff.stdout) > 1_000_000:
                    raise IsolatedGoalRuntimeError("worker_patch_size_limit_exceeded")
                if not isinstance(receipt, dict):
                    raise IsolatedGoalRuntimeError("worker_receipt_shape_invalid")
                patch = diff.stdout
                receipt["patch_base64"] = base64.b64encode(patch).decode("ascii")
                receipt["patch_sha256"] = hashlib.sha256(patch).hexdigest()
                receipt["changed_paths"] = sorted(changed)
                return receipt
            finally:
                # Never retain task output as a branch or commit.
                subprocess.run(
                    ["git", "-C", str(self.repo_root), "worktree", "remove", "--force", str(worktree)],
                    capture_output=True, text=True, check=False, timeout=30,
                )


def isolated_goal_runtime_worker_factory(
    *, repo_root: str | Path, scratch_root: str | Path,
    recovery_ai_state_path: str | Path,
    runner: Callable | None = None, current_sha: Callable[[], str] | None = None,
):
    """Return a worker factory with an isolated copy of the canonical Recovery AI state."""
    root = Path(repo_root).resolve(strict=True)
    scratch = Path(scratch_root).resolve()
    try:
        recovery_source = Path(recovery_ai_state_path).resolve(strict=True)
        recovery_snapshot = json.loads(recovery_source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise IsolatedGoalRuntimeError("canonical_recovery_ai_state_unreadable") from None
    if (
        not isinstance(recovery_snapshot, dict)
        or type(recovery_snapshot.get("schema_version")) is not int
        or recovery_snapshot.get("schema_version") != 1
        or not isinstance(recovery_snapshot.get("tasks"), dict)
        or "checkpoint" not in recovery_snapshot
    ):
        raise IsolatedGoalRuntimeError("canonical_recovery_ai_state_invalid")
    if not root.is_dir() or not (root / ".git").exists():
        raise IsolatedGoalRuntimeError("git_repository_root_required")
    scratch.mkdir(parents=True, exist_ok=True)
    if not os.access(scratch, os.W_OK):
        raise IsolatedGoalRuntimeError("worker_scratch_not_writable")

    def factory(task, lease, instruction, allowed_paths):
        if task.get("base_sha") != _git(root, "rev-parse", "HEAD"):
            raise IsolatedGoalRuntimeError("worker_factory_base_sha_mismatch")
        return _IsolatedGoalRuntimeWorker(
            repo_root=root, scratch_root=scratch, task=task,
            recovery_ai_state=recovery_snapshot,
            runner=runner, current_sha=current_sha,
        )
    return factory
