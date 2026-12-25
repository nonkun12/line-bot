"""Execute one already-consumed repair permit in an isolated, test-only sandbox.

This module never touches the durable queue, parent HOLD, normal task queue,
retry/resume, merge, or deployment. It applies a pre-approved patch only to a
temporary repository copy and runs exactly one allowlisted pytest file there.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.autonomous_test_sandbox import SandboxError, run_sandboxed_pytest


class RepairChildExecutionError(RuntimeError):
    """A repair child could not be executed within its signed scope."""


_PATCH_PATH = re.compile(r"^(?:---|\+\+\+) [ab]/([^\t\n]+)(?:\t.*)?$", re.MULTILINE)
_FORBIDDEN_FLAGS = {
    "retry_authorized": True,
    "resume_authorized": True,
    "hold_clear_authorized": True,
    "merge_deploy_authorized": True,
    "patch_authorized": True,
}


def _file_inventory(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if relative == ".git" or relative.startswith(".git/"):
            continue
        if path.is_symlink():
            result[relative] = "symlink:" + os.readlink(path)
        elif path.is_file():
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _validate_patch_scope(patch: str, allowed_path: str) -> None:
    if not isinstance(patch, str) or not patch or "\x00" in patch:
        raise RepairChildExecutionError("repair_child_patch_invalid")
    paths = _PATCH_PATH.findall(patch)
    if len(paths) != 2 or paths[0] != allowed_path or paths[1] != allowed_path:
        raise RepairChildExecutionError("repair_child_patch_scope_mismatch")
    if any(part in ("", ".", "..") for part in Path(allowed_path).parts):
        raise RepairChildExecutionError("repair_child_path_escape")
    if not allowed_path.startswith("tests/") or "\\" in allowed_path:
        raise RepairChildExecutionError("repair_child_path_not_test_only")


def execute_repair_child(
    *,
    authorization: dict[str, Any],
    consumption: dict[str, Any],
    repo_root: str | Path,
    patch_text: str,
    test_path: str,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Run exactly one test in a throwaway copy after validating its patch digest.

    consumption must be the successful durable result of
    consume_repair_child_authorization(). This function cannot consume or
    reissue permits and does not mutate the supplied repository.
    """
    if not isinstance(authorization, dict) or authorization.get("scope") != "repair_only":
        raise RepairChildExecutionError("repair_child_authorization_invalid")
    if not isinstance(consumption, dict) or consumption.get("status") != "CONSUMED":
        raise RepairChildExecutionError("repair_child_authorization_not_consumed")
    if (consumption.get("execution_authorized") is not True
            or any(consumption.get(key) is not False for key in _FORBIDDEN_FLAGS)):
        raise RepairChildExecutionError("repair_child_authority_escalation")
    allowed = authorization.get("allowed_paths")
    if not isinstance(allowed, list) or len(allowed) != 1 or test_path != allowed[0]:
        raise RepairChildExecutionError("repair_child_test_path_mismatch")
    if consumption.get("child_task_id") != authorization.get("child_task_id"):
        raise RepairChildExecutionError("repair_child_identity_mismatch")
    if consumption.get("repair_patch_sha256") != authorization.get("repair_patch_sha256"):
        raise RepairChildExecutionError("repair_child_patch_binding_mismatch")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 180:
        raise RepairChildExecutionError("repair_child_timeout_invalid")

    patch_bytes = patch_text.encode("utf-8")
    digest = hashlib.sha256(patch_bytes).hexdigest()
    if digest != authorization.get("repair_patch_sha256"):
        raise RepairChildExecutionError("repair_child_patch_digest_mismatch")
    _validate_patch_scope(patch_text, test_path)

    source = Path(repo_root).resolve(strict=True)
    if not source.is_dir() or not (source / ".git").is_dir():
        raise RepairChildExecutionError("repair_child_repository_invalid")
    target = source / test_path
    cursor = source
    for part in Path(test_path).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise RepairChildExecutionError("repair_child_test_symlink_rejected")
    if not target.is_file() or not target.resolve().is_relative_to(source):
        raise RepairChildExecutionError("repair_child_test_missing_or_outside_repository")

    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="orca-repair-child-", dir="/tmp") as temp:
            staged = Path(temp) / "repo"
            shutil.copytree(
                source, staged, symlinks=True,
                ignore=shutil.ignore_patterns(".venv", "venv", "__pycache__",
                                              ".pytest_cache", ".mypy_cache", ".ruff_cache"),
            )
            before = _file_inventory(staged)
            check = subprocess.run(
                ["git", "apply", "--check", "--whitespace=error", "-"],
                cwd=staged, input=patch_text, text=True, capture_output=True,
                timeout=10, env={"PATH": os.defpath, "LANG": "C"},
            )
            if check.returncode != 0:
                raise RepairChildExecutionError("repair_child_patch_check_failed")
            applied = subprocess.run(
                ["git", "apply", "--whitespace=error", "-"],
                cwd=staged, input=patch_text, text=True, capture_output=True,
                timeout=10, env={"PATH": os.defpath, "LANG": "C"},
            )
            if applied.returncode != 0:
                raise RepairChildExecutionError("repair_child_patch_apply_failed")
            after = _file_inventory(staged)
            changed = sorted(
                path for path in set(before) | set(after)
                if before.get(path) != after.get(path)
            )
            if changed != [test_path]:
                raise RepairChildExecutionError("repair_child_changed_path_outside_allowlist")
            if (staged / test_path).is_symlink() or not (staged / test_path).is_file():
                raise RepairChildExecutionError("repair_child_test_file_invalid")

            completed = run_sandboxed_pytest(
                staged, test_path, timeout=timeout_seconds,
            )
            elapsed = time.monotonic() - started
            return {
                "status": "SUCCEEDED" if completed.returncode == 0 else "FAILED",
                "child_task_id": authorization["child_task_id"],
                "test_path": test_path,
                "patch_sha256": digest,
                "changed_paths": changed,
                "returncode": completed.returncode,
                "stdout": completed.stdout[-12000:],
                "stderr": completed.stderr[-12000:],
                "elapsed_seconds": round(elapsed, 3),
                "timeout_seconds": timeout_seconds,
                "cpu_limit_seconds": 180,
                "memory_limit_bytes": 4294967296,
                "parent_hold_mutated": False,
                "retry_authorized": False,
                "resume_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            }
    except RepairChildExecutionError:
        raise
    except (OSError, shutil.Error, subprocess.SubprocessError, SandboxError) as exc:
        raise RepairChildExecutionError(
            "repair_child_sandbox_failed:" + type(exc).__name__
        ) from None
