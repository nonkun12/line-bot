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
    diff_headers = re.findall(
        r"^diff --git a/([^ ]+) b/([^ ]+)$", patch, re.MULTILINE
    )
    if diff_headers and (
        len(diff_headers) != 1 or diff_headers[0] != (allowed_path, allowed_path)
    ):
        raise RepairChildExecutionError("repair_child_patch_metadata_scope_mismatch")
    if any(line.startswith((
        "rename from ", "rename to ", "copy from ", "copy to ",
        "new file mode ", "deleted file mode ", "GIT binary patch",
        "Binary files ",
    )) for line in patch.splitlines()):
        raise RepairChildExecutionError("repair_child_patch_metadata_unsupported")
    if any(part in ("", ".", "..") for part in allowed_path.split("/")):
        raise RepairChildExecutionError("repair_child_path_escape")
    if not allowed_path.startswith("tests/") or "\\" in allowed_path:
        raise RepairChildExecutionError("repair_child_path_not_test_only")


def execute_repair_child(
    *,
    store: Any,
    authorization: dict[str, Any],
    expected: dict[str, Any],
    public_keys: dict[str, str],
    repo_root: str | Path,
    patch_text: str,
    test_path: str,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Consume a signed permit and run one test in a throwaway repository copy.

    The durable authorization is consumed only after patch digest, patch scope,
    patch applicability, and the final changed-path set have been verified.
    """
    if not isinstance(authorization, dict) or authorization.get("scope") != "repair_only":
        raise RepairChildExecutionError("repair_child_authorization_invalid")
    allowed = authorization.get("allowed_paths")
    if not isinstance(allowed, list) or len(allowed) != 1 or test_path != allowed[0]:
        raise RepairChildExecutionError("repair_child_test_path_mismatch")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 180:
        raise RepairChildExecutionError("repair_child_timeout_invalid")
    if not isinstance(patch_text, str) or not patch_text or "\\x00" in patch_text:
        raise RepairChildExecutionError("repair_child_patch_invalid")

    patch_bytes = patch_text.encode("utf-8")
    digest = hashlib.sha256(patch_bytes).hexdigest()
    if digest != authorization.get("repair_patch_sha256"):
        raise RepairChildExecutionError("repair_child_patch_digest_mismatch")
    _validate_patch_scope(patch_text, test_path)

    source = Path(repo_root).resolve(strict=True)
    if not source.is_dir() or not (source / ".git").exists():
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
            staged_git = staged / ".git"
            if staged_git.is_dir():
                shutil.rmtree(staged_git)
            elif staged_git.exists():
                staged_git.unlink()
            initialized = subprocess.run(
                ["git", "init", "-q"], cwd=staged, text=True,
                capture_output=True, timeout=10,
                env={"PATH": os.defpath, "LANG": "C"},
            )
            if initialized.returncode != 0:
                raise RepairChildExecutionError("repair_child_staging_git_init_failed")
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

            from scripts.orca_repair_child_authorization import (
                RepairChildAuthorizationError, consume_repair_child_authorization,
            )
            try:
                consumption = consume_repair_child_authorization(
                    store=store, authorization=authorization, expected=expected,
                    public_keys=public_keys,
                )
            except RepairChildAuthorizationError:
                raise RepairChildExecutionError(
                    "repair_child_authorization_consumption_failed"
                ) from None
            if (consumption.get("status") != "CONSUMED"
                    or consumption.get("execution_authorized") is not True
                    or consumption.get("child_task_id") != authorization.get("child_task_id")
                    or consumption.get("repair_patch_sha256") != digest
                    or any(consumption.get(key) is not False for key in _FORBIDDEN_FLAGS)):
                raise RepairChildExecutionError("repair_child_consumption_result_invalid")

            try:
                completed = run_sandboxed_pytest(
                    staged, test_path, timeout=timeout_seconds,
                )
                returncode = completed.returncode
                stdout, stderr = completed.stdout, completed.stderr
            except Exception as exc:
                returncode = 125
                stdout, stderr = "", "sandbox_execution_error:" + type(exc).__name__
            elapsed = time.monotonic() - started
            result = {
                "status": "SUCCEEDED" if returncode == 0 else "FAILED",
                "child_task_id": authorization["child_task_id"],
                "test_path": test_path,
                "patch_sha256": digest,
                "changed_paths": changed,
                "returncode": returncode,
                "stdout": stdout[-12000:],
                "stderr": stderr[-12000:],
                "elapsed_seconds": round(elapsed, 3),
                "timeout_seconds": timeout_seconds,
                "cpu_limit_seconds": 180,
                "memory_limit_bytes": 4294967296,
                "parent_hold_mutated": False,
                "patch_authorized": False,
                "retry_authorized": False,
                "resume_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            }
            from scripts.orca_repair_child_receipts import (
                RepairChildReceiptError, persist_repair_child_result,
            )
            try:
                persisted = persist_repair_child_result(
                    store=store, authorization=authorization,
                    consumption=consumption, execution=result,
                )
            except RepairChildReceiptError:
                raise RepairChildExecutionError(
                    "repair_child_durable_result_receipt_failed"
                ) from None
            result["durable_receipt"] = persisted["receipt"]
            result["receipt_commit_sha"] = persisted["commit_sha"]
            return result
    except RepairChildExecutionError:
        raise
    except (OSError, shutil.Error, subprocess.SubprocessError, SandboxError) as exc:
        raise RepairChildExecutionError(
            "repair_child_sandbox_failed:" + type(exc).__name__
        ) from None
