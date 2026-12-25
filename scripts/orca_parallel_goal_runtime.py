"""Provision one disposable Git worktree per concurrently leased Goal Runtime worker."""
from __future__ import annotations

import base64
import fcntl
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


def _git_worktree_metadata_lock(scratch_root: Path):
    """Serialize Git's shared worktree metadata mutations across parallel workers."""
    class _Lock:
        def __enter__(self):
            self.fd = os.open(
                scratch_root / ".git-worktree-metadata.lock",
                os.O_CREAT | os.O_RDWR,
                0o600,
            )
            fcntl.flock(self.fd, fcntl.LOCK_EX)
            return self

        def __exit__(self, exc_type, exc, traceback):
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            return False

    return _Lock()


def _within_scope(path: str, allowed_paths: list[str]) -> bool:
    candidate = PurePosixPath(path)
    if candidate.is_absolute() or ".." in candidate.parts or "\\" in path:
        return False
    return any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in allowed_paths)


class _IsolatedGoalRuntimeWorker:
    def __init__(self, *, repo_root: Path, scratch_root: Path,
                 task: dict[str, Any], catalog_snapshot: str,
                 runner=None, current_sha=None):
        self.repo_root = repo_root
        self.scratch_root = scratch_root
        self.task = task
        self.catalog_snapshot = catalog_snapshot
        self.catalog_sha256 = hashlib.sha256(catalog_snapshot.encode("utf-8")).hexdigest()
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
            with _git_worktree_metadata_lock(self.scratch_root):
                _git(self.repo_root, "worktree", "add", "--detach", str(worktree), base_sha)
            try:
                if worktree.is_symlink() or _git(worktree, "rev-parse", "--show-toplevel") != str(worktree):
                    raise IsolatedGoalRuntimeError("worker_worktree_root_invalid")
                catalog_path = Path(temp) / "task-catalog.json"
                catalog_path.write_text(self.catalog_snapshot, encoding="utf-8")
                catalog_path.chmod(0o400)
                state_path = Path(temp) / "runtime-state.json"
                # The Goal Runtime bridge reads this state before it claims any
                # task. Without an initialized file, read_json() converts the
                # missing file into ValueError and every isolated worker fails
                # before producing any evidence.
                state_path.write_text(
                    json.dumps({"completed": []}, sort_keys=True) + "\n", encoding="utf-8"
                )
                worker = GoalRuntimeWorker(
                    catalog_path=catalog_path,
                    state_path=state_path,
                    stop_file=Path(temp) / "stop",
                    goal_state_output=Path(temp) / "goal-state.json",
                    results_path=Path(temp) / "results.jsonl",
                    runner=self.runner, current_sha=self.current_sha, root=worktree,
                )
                receipt = worker.run_claimed_task(
                    task=task, instruction=instruction, allowed_paths=allowed_paths,
                )
                try:
                    catalog_after = catalog_path.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    raise IsolatedGoalRuntimeError("worker_catalog_snapshot_unavailable") from None
                if hashlib.sha256(catalog_after.encode("utf-8")).hexdigest() != self.catalog_sha256:
                    raise IsolatedGoalRuntimeError("worker_catalog_snapshot_modified")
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
                with _git_worktree_metadata_lock(self.scratch_root):
                    subprocess.run(
                        ["git", "-C", str(self.repo_root), "worktree", "remove", "--force", str(worktree)],
                        capture_output=True, text=True, check=False, timeout=30,
                    )


def isolated_goal_runtime_worker_factory(
    *, repo_root: str | Path, scratch_root: str | Path,
    catalog: dict[str, Any] | None = None,
    runner: Callable | None = None, current_sha: Callable[[], str] | None = None,
):
    """Return the worker_factory expected by orca_multi_lease_runtime.run_parallel."""
    root = Path(repo_root).resolve(strict=True)
    scratch = Path(scratch_root).resolve()
    if not root.is_dir() or not (root / ".git").exists():
        raise IsolatedGoalRuntimeError("git_repository_root_required")
    scratch.mkdir(parents=True, exist_ok=True)
    if not os.access(scratch, os.W_OK):
        raise IsolatedGoalRuntimeError("worker_scratch_not_writable")
    if catalog is None:
        try:
            catalog = json.loads(
                (root / ".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, ValueError):
            raise IsolatedGoalRuntimeError("worker_catalog_snapshot_unavailable") from None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise IsolatedGoalRuntimeError("worker_catalog_snapshot_invalid")
    # Keep immutable base entries, but give each detached worker only its
    # own signed Recovery child. The run-level catalog contains all three
    # children; exposing all of them to every runner would violate the
    # child runner's one-child admission boundary.
    base_tasks = [
        row for row in catalog["tasks"]
        if not isinstance(row, dict) or not isinstance(row.get("recovery_parent_task_id"), str)
    ]
    recovery_children = [
        row for row in catalog["tasks"]
        if isinstance(row, dict) and isinstance(row.get("recovery_parent_task_id"), str)
    ]
    child_ids = [row.get("id") for row in recovery_children]
    if len(child_ids) != len(set(child_ids)):
        raise IsolatedGoalRuntimeError("worker_recovery_child_ids_ambiguous")
    if any(row.get("recovery_requires_human_approval") is not True for row in recovery_children):
        raise IsolatedGoalRuntimeError("worker_recovery_child_approval_marker_invalid")

    def factory(task, lease, instruction, allowed_paths):
        if task.get("base_sha") != _git(root, "rev-parse", "HEAD"):
            raise IsolatedGoalRuntimeError("worker_factory_base_sha_mismatch")
        selected_catalog = catalog
        if recovery_children:
            task_id = task.get("task_id")
            matches = [row for row in recovery_children if row.get("id") == task_id]
            if (
                len(matches) != 1
                or not isinstance(task.get("approval"), dict)
                or (
                    "recovery_parent_task_id" in task
                    and task.get("recovery_parent_task_id") != matches[0].get("recovery_parent_task_id")
                )
                or task.get("instruction_sha256") != hashlib.sha256(instruction.encode("utf-8")).hexdigest()
                or task.get("allowed_paths") != allowed_paths
                or matches[0].get("instruction") != instruction
                or matches[0].get("allowed_paths") != allowed_paths
            ):
                raise IsolatedGoalRuntimeError("worker_recovery_child_binding_invalid")
            selected_catalog = dict(catalog)
            selected_catalog["tasks"] = base_tasks + [matches[0]]
        catalog_snapshot = json.dumps(
            selected_catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ) + "\n"
        return _IsolatedGoalRuntimeWorker(
            repo_root=root, scratch_root=scratch, task=task,
            catalog_snapshot=catalog_snapshot,
            runner=runner, current_sha=current_sha,
        )
    return factory
