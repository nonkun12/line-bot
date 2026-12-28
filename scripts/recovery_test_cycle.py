"""Run a recovered worker patch through isolated pytest and post-generation REA.

The candidate is applied only inside a disposable git worktree. This module never
updates the source checkout, queue, branch refs, pull requests, or deployment.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PATCH_BYTES = 1_000_000


class RecoveryTestCycleError(RuntimeError):
    """A candidate cannot safely enter the isolated verification cycle."""


def _run(
    args: list[str], *, cwd: Path, timeout: int = 60,
    input_text: str | None = None, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, input=input_text, text=True, capture_output=True,
        timeout=timeout, check=False, env=env,
    )


def _safe_path(path: Any) -> bool:
    if not isinstance(path, str) or not path or path != path.strip() or path.startswith("/") or "\\" in path:
        return False
    parts = path.split("/")
    return all(part not in {"", ".", ".."} for part in parts)


def _safe_scope(scope: Any) -> bool:
    if not isinstance(scope, str) or not scope or scope != scope.strip():
        return False
    normalized = scope[:-1] if scope.endswith("/") else scope
    return _safe_path(normalized)


def _pytest_args(worktree: Path, changed_paths: list[str]) -> list[str]:
    """Run changed test files for test-only patches; retain the full suite for code patches."""
    test_only = bool(changed_paths) and all(
        path.startswith("tests/test_")
        and path.endswith(".py")
        and (worktree / path).is_file()
        for path in changed_paths
    )
    if test_only:
        return ["-m", "pytest", "-q", *sorted(changed_paths)]
    return ["-m", "pytest", "-q"]


def validate_candidate_patch(
    row: dict[str, Any], *, task_id: str, base_sha: str, allowed_paths: list[str],
) -> tuple[bytes, list[str]]:
    """Validate the digest, identity, patch headers, and task-scoped path allowlist."""
    if not isinstance(row, dict) or row.get("task_id", task_id) != task_id:
        raise RecoveryTestCycleError("candidate_task_identity_mismatch")
    if not isinstance(base_sha, str) or not _SHA40.fullmatch(base_sha):
        raise RecoveryTestCycleError("candidate_base_sha_invalid")
    if not isinstance(allowed_paths, list) or not allowed_paths or not all(_safe_scope(p) for p in allowed_paths):
        raise RecoveryTestCycleError("candidate_allowlist_invalid")
    encoded = row.get("patch_base64")
    digest = row.get("patch_sha256")
    changed = row.get("changed_paths")
    if not isinstance(encoded, str) or not isinstance(digest, str) or not _SHA64.fullmatch(digest):
        raise RecoveryTestCycleError("candidate_patch_envelope_missing")
    try:
        patch = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        raise RecoveryTestCycleError("candidate_patch_encoding_invalid") from None
    if not patch or len(patch) > _MAX_PATCH_BYTES or hashlib.sha256(patch).hexdigest() != digest:
        raise RecoveryTestCycleError("candidate_patch_digest_or_size_invalid")
    if not isinstance(changed, list) or not changed or any(not _safe_path(p) for p in changed) or len(changed) != len(set(changed)):
        raise RecoveryTestCycleError("candidate_changed_paths_invalid")
    headers: list[str] = []
    try:
        lines = patch.decode("utf-8", errors="strict").splitlines()
    except UnicodeDecodeError:
        raise RecoveryTestCycleError("candidate_patch_not_utf8") from None
    for line in lines:
        if line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/(.+) b/(.+)", line)
            if not match or match.group(1) != match.group(2) or not _safe_path(match.group(1)):
                raise RecoveryTestCycleError("candidate_patch_path_header_invalid")
            headers.append(match.group(1))
    if not headers or len(headers) != len(set(headers)) or set(headers) != set(changed):
        raise RecoveryTestCycleError("candidate_patch_paths_mismatch")
    for path in changed:
        if not any(path == scope.rstrip("/") or path.startswith(scope.rstrip("/") + "/") for scope in allowed_paths):
            raise RecoveryTestCycleError("candidate_path_outside_task_allowlist")
    return patch, sorted(changed)


def _find_patch_row(
    worker: dict[str, Any], *, base_sha: str, artifact_dir: Path = Path("/tmp"),
) -> dict[str, Any] | None:
    """Accept one queue patch envelope or one exact worker patch artifact."""
    rows = list(worker.values())
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise RecoveryTestCycleError("recovery_cycle_requires_exactly_one_worker")
    row = rows[0]
    if isinstance(row.get("patch_base64"), str):
        return row
    diagnostic = row.get("worker_diagnostic")
    if isinstance(diagnostic, dict) and isinstance(diagnostic.get("patch_base64"), str):
        return diagnostic

    # Failed worker receipts can omit the patch envelope even though the
    # isolated worker safely exported its digest-bound patch artifact.
    candidates = sorted(artifact_dir.glob("goal-worker-*.patch"))
    if not candidates:
        return None
    if len(candidates) != 1:
        raise RecoveryTestCycleError("worker_patch_artifact_ambiguous")
    patch_path = candidates[0]
    metadata_path = patch_path.with_suffix(patch_path.suffix + ".json")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        patch = patch_path.read_bytes()
    except (OSError, UnicodeError, ValueError):
        raise RecoveryTestCycleError("worker_patch_artifact_unreadable") from None
    if not isinstance(metadata, dict):
        raise RecoveryTestCycleError("worker_patch_artifact_metadata_invalid")
    if metadata.get("base_sha") != base_sha:
        raise RecoveryTestCycleError("worker_patch_artifact_base_sha_mismatch")
    return {
        "patch_base64": base64.b64encode(patch).decode("ascii"),
        "patch_sha256": metadata.get("patch_sha256"),
        "changed_paths": metadata.get("changed_paths"),
    }


def run_cycle(
    *, results_path: Path, catalog_path: Path, repo_root: Path,
    output_path: Path, base_sha: str, pytest_timeout: int = 600,
) -> dict[str, Any]:
    """Test one recovered patch in a disposable worktree and run the REA gate."""
    record: dict[str, Any] = {
        "schema_version": 1, "status": "BLOCKED", "phase": "PREPARE",
        "base_sha": base_sha, "pytest": "NOT_RUN", "rea": "NOT_RUN",
        "source": {
            "repository": os.environ.get("GITHUB_REPOSITORY"),
            "run_id": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "workflow": os.environ.get("GITHUB_WORKFLOW"),
            "workflow_ref": os.environ.get("GITHUB_WORKFLOW_REF"),
            "sha": base_sha,
        },
        "execution_authorized": False, "retry_authorized": False,
        "resume_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "task_completion_authorized": False,
        "dispatch_authorized": False, "merge_deploy_authorized": False,
    }
    worktree: Path | None = None
    try:
        payload = json.loads(results_path.read_text(encoding="utf-8"))
        workers = payload.get("workers") if isinstance(payload, dict) else None
        if not isinstance(workers, dict) or len(workers) != 1:
            raise RecoveryTestCycleError("recovery_cycle_requires_exactly_one_worker")
        task_id, _ = next(iter(workers.items()))
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", task_id):
            raise RecoveryTestCycleError("candidate_task_id_invalid")
        row = _find_patch_row(workers, base_sha=base_sha)
        if row is None:
            record.update(status="NOT_RUN", phase="NO_CANDIDATE", reason_code="candidate_patch_missing", task_id=task_id)
            return record
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
            raise RecoveryTestCycleError("candidate_catalog_invalid")
        entries = [item for item in catalog["tasks"] if isinstance(item, dict) and item.get("id") == task_id]
        if len(entries) != 1:
            raise RecoveryTestCycleError("candidate_catalog_task_missing_or_ambiguous")
        allowed = entries[0].get("allowed_paths")
        patch, changed = validate_candidate_patch(row, task_id=task_id, base_sha=base_sha, allowed_paths=allowed)
        record.update(task_id=task_id, changed_paths=changed, patch_sha256=hashlib.sha256(patch).hexdigest(), phase="ISOLATED_APPLY")
        temp_root = Path(tempfile.mkdtemp(prefix="recovery-test-cycle-", dir=os.environ.get("RUNNER_TEMP")))
        worktree = temp_root / "worktree"
        add = _run(["git", "worktree", "add", "--detach", str(worktree), base_sha], cwd=repo_root)
        if add.returncode != 0:
            raise RecoveryTestCycleError("candidate_base_worktree_unavailable")
        apply = _run(["git", "apply", "--check", "--"], cwd=worktree, input_text=patch.decode("utf-8"))
        if apply.returncode != 0:
            raise RecoveryTestCycleError("candidate_patch_apply_check_failed")
        applied = _run(["git", "apply", "--"], cwd=worktree, input_text=patch.decode("utf-8"))
        if applied.returncode != 0:
            raise RecoveryTestCycleError("candidate_patch_apply_failed")
        actual = _run(["git", "diff", "--name-only", "--"], cwd=worktree)
        actual_paths = sorted(line for line in actual.stdout.splitlines() if line)
        if actual.returncode != 0 or actual_paths != changed:
            raise RecoveryTestCycleError("candidate_applied_paths_mismatch")

        # Commit only inside the disposable worktree so the existing trusted
        # worker sandbox can clone this exact candidate and run tests with no
        # credentials, host PID visibility, or network access.
        identity = _run(["git", "config", "user.name", "Recovery Test Cycle"], cwd=worktree)
        email = _run(["git", "config", "user.email", "recovery-test-cycle@localhost"], cwd=worktree)
        if identity.returncode or email.returncode:
            raise RecoveryTestCycleError("temporary_git_identity_unavailable")
        staged = _run(["git", "add", "--", *changed], cwd=worktree)
        if staged.returncode:
            raise RecoveryTestCycleError("candidate_stage_failed")
        commit = _run(["git", "commit", "-m", "test-cycle: isolated recovery candidate"], cwd=worktree)
        if commit.returncode:
            raise RecoveryTestCycleError("candidate_temporary_commit_failed")
        head = _run(["git", "rev-parse", "HEAD"], cwd=worktree)
        if head.returncode or not _SHA40.fullmatch(head.stdout.strip()):
            raise RecoveryTestCycleError("candidate_temporary_head_invalid")

        record["phase"] = "PYTEST"
        pytest_args = _pytest_args(worktree, changed)
        record["pytest_scope"] = "changed_test_files" if len(pytest_args) > 3 else "full_suite"
        record["pytest_targets"] = pytest_args[3:] if len(pytest_args) > 3 else ["<full-suite>"]
        from scripts.autonomous_worker_sandbox import WorkerSandboxError, run_sandboxed_worker
        try:
            test = run_sandboxed_worker(
                worktree, pytest_args,
                environment={}, timeout=pytest_timeout,
            )
        except WorkerSandboxError as exc:
            raise RecoveryTestCycleError("pytest_sandbox_" + type(exc).__name__) from exc
        record["pytest"] = "PASS" if test.returncode == 0 else ("TIMEOUT" if test.returncode == 124 else "FAIL")
        record["pytest_exit_code"] = test.returncode
        record["pytest_output_sha256"] = hashlib.sha256((test.stdout + test.stderr).encode("utf-8")).hexdigest()
        record["pytest_summary"] = next(
            (line.strip()[:240] for line in reversed(test.stdout.splitlines()) if " passed" in line or " failed" in line),
            "pytest_summary_unavailable",
        )
        if test.returncode != 0:
            # Keep a bounded diagnostic in the receipt so isolated retest
            # failures are actionable without exposing the full test log.
            diagnostic = (test.stderr or test.stdout or "pytest_output_empty")
            diagnostic = " ".join(diagnostic.split())[-1800:]
            record.update(
                status="FAIL", phase="RETEST_FAILED",
                reason_code="candidate_pytest_failed",
                pytest_diagnostic=diagnostic,
            )
            return record

        record["phase"] = "POST_GENERATION_REA"
        from scripts.rea_post_generation_gate import verify_generated_commit
        rea = verify_generated_commit(
            worktree, base_sha=base_sha, target_sha=head.stdout.strip(), allowed_paths=changed,
        )
        record.update(
            status="PASS", phase="VERIFIED_SUCCESS", rea="PASS",
            candidate_commit_sha=head.stdout.strip(), rea_diff_sha256=rea["diff_sha256"],
            reason_code="isolated_pytest_and_rea_pass",
        )
        return record
    except subprocess.TimeoutExpired:
        record.update(status="FAIL", phase="RETEST_TIMEOUT", pytest="TIMEOUT", reason_code="candidate_pytest_timeout")
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        reason = str(exc)
        if not reason or len(reason) > 100 or not reason.replace("_", "").isalnum():
            reason = type(exc).__name__
        record.update(status="BLOCKED", phase="BLOCKED", reason_code=reason)
        return record
    finally:
        if worktree is not None:
            _run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo_root)
            shutil.rmtree(worktree.parent, ignore_errors=True)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", default="/tmp/orca-multi-lease-results.json")
    parser.add_argument("--catalog", default=".github/autonomous-loop-task-catalog.json")
    parser.add_argument("--output", default="/tmp/recovery-test-cycle.json")
    parser.add_argument("--base-sha", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument("--pytest-timeout", type=int, default=600)
    args = parser.parse_args()
    result = run_cycle(
        results_path=Path(args.results), catalog_path=Path(args.catalog),
        repo_root=Path.cwd(), output_path=Path(args.output),
        base_sha=args.base_sha, pytest_timeout=args.pytest_timeout,
    )
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"PASS", "NOT_RUN"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
