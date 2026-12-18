"""Run one catalog-preapproved repair for a failed distributed-loop task.

This entrypoint is deliberately narrow: one task, one exact catalog patch, one
one-shot authorization, independent post-repair REA, and a mandatory human
review barrier before the task can re-enter the queue.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

# Direct execution (python scripts/<entrypoint>.py) puts scripts/ rather than
# the repository root on sys.path. Add the trusted checkout root so absolute
# package imports such as `from scripts...` work in GitHub-hosted runners.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.loop_failure_codes import failure_code_category, is_safe_failure_code

REPAIRABLE = {"test_regression", "timeout", "process_crash"}


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("json_object_required")
    return value


def run_recovery(
    results_path: str | Path,
    recovery_state_path: str | Path,
    catalog_path: str | Path,
    *,
    env: dict[str, str] | None = None,
    repo_root: str | Path | None = None,
    repair_runner=None,
) -> dict[str, Any]:
    """Attempt at most one preapproved deterministic repair; never resume."""
    results_file = Path(results_path)
    state_file = Path(recovery_state_path)
    catalog_file = Path(catalog_path)
    try:
        rows = [
            json.loads(line)
            for line in results_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        state = _load_json(state_file)
        catalog = _load_json(catalog_file)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return {"status": "BLOCKED", "reason_code": "recovery_evidence_unreadable"}

    if len(rows) != 1 or not isinstance(rows[0], dict):
        return {"status": "SKIPPED", "reason_code": "single_task_failure_required"}
    row = rows[0]
    if repo_root is not None:
        import subprocess
        try:
            observed_head = subprocess.run(
                ["git", "-C", str(Path(repo_root).resolve()), "rev-parse", "HEAD"],
                check=True, capture_output=True, text=True, timeout=15,
            ).stdout.strip()
            observed_status = subprocess.run(
                ["git", "-C", str(Path(repo_root).resolve()), "status", "--porcelain", "--untracked-files=all"],
                check=True, capture_output=True, text=True, timeout=15,
            ).stdout.strip()
        except Exception:
            return {"status": "BLOCKED", "reason_code": "source_repository_state_unverified"}
        if (
            not isinstance(row.get("base_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", row["base_sha"])
            or row["base_sha"] != observed_head
            or observed_status
        ):
            return {"status": "SKIPPED", "reason_code": "source_run_base_or_worktree_mismatch"}
    task_id = row.get("task_id")
    if (
        not isinstance(task_id, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id)
        or row.get("status") not in {"FAIL", "TIMEOUT"}
        or type(row.get("exit_code")) is not int
        or row.get("exit_code") == 0
    ):
        return {"status": "SKIPPED", "reason_code": "task_failure_not_repairable"}

    # The run artifact contains the Recovery AI document itself; accept the
    # outer durable-state envelope too for local/manual invocations.
    recovery = state.get("recovery_ai", state)
    records = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = records.get(task_id) if isinstance(records, dict) else None
    if isinstance(record, dict) and ("failure_code" in row or "last_failure_code" in record):
        failure_code = row.get("failure_code")
        if (
            not is_safe_failure_code(failure_code)
            or record.get("last_failure_code") != failure_code
        ):
            return {"status": "SKIPPED", "reason_code": "recovery_failure_code_mismatch"}
        if failure_code_category(failure_code) != record.get("last_category"):
            return {"status": "SKIPPED", "reason_code": "recovery_failure_code_category_mismatch"}
    if (
        not isinstance(record, dict)
        or record.get("last_decision_action") != "REPAIR_ONCE"
        or record.get("held") is not False
        or record.get("last_category") not in REPAIRABLE
        or type(record.get("same_fingerprint_attempts")) is not int
        or record.get("same_fingerprint_attempts") != 1
        or record.get("resume_requires_review", False) is not False
        or not isinstance(record.get("last_fingerprint"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["last_fingerprint"])
    ):
        return {"status": "SKIPPED", "reason_code": "recovery_ai_did_not_authorize_repair"}

    tasks = catalog.get("tasks")
    matches = [
        item for item in tasks
        if isinstance(item, dict) and item.get("id") == task_id
    ] if isinstance(tasks, list) else []
    if len(matches) != 1:
        return {"status": "BLOCKED", "reason_code": "catalog_task_identity_invalid"}
    task = matches[0]
    patch = task.get("repair_patch")
    patch_sha = task.get("repair_patch_sha256")
    allowed_paths = task.get("allowed_paths")
    runtime_env = __import__("os").environ if env is None else env
    local_model_ready = str(runtime_env.get("LOCAL_MODEL_INFERENCE_VERIFIED", "")).casefold() == "true"
    catalog_patch_ready = (
        isinstance(patch, str)
        and isinstance(patch_sha, str)
        and hashlib.sha256(patch.encode("utf-8")).hexdigest() == patch_sha
    )
    if (
        task.get("execution_approved") is not True
        or task.get("repair_approved") is not True
        or not isinstance(allowed_paths, list)
        or not allowed_paths
        or not all(
            isinstance(path, str) and path.startswith("tests/") and path.endswith(".py")
            for path in allowed_paths
        )
        or not (catalog_patch_ready or local_model_ready)
    ):
        return {"status": "SKIPPED", "reason_code": "separate_catalog_repair_approval_or_verified_local_model_missing"}

    if repair_runner is None:
        from scripts.loop_self_heal_dispatch import maybe_run_repair
        repair_runner = maybe_run_repair

    recovery_result = {
        "recorded": True,
        "decision": {"action": "REPAIR_ONCE", "reason": "bounded_repair_attempt"},
    }
    result = repair_runner(
        task_id,
        recovery_result,
        tasks,
        state_file,
        env=runtime_env,
    )
    if not isinstance(result, dict):
        return {"status": "BLOCKED", "reason_code": "repair_result_invalid"}
    if result.get("status") != "REPAIR_VERIFIED":
        return {
            "status": "BLOCKED",
            "reason_code": str(result.get("reason_code", "repair_not_verified")),
            "task_id": task_id,
            "repair_executed": result.get("repair_executed") is True,
            "hold_clear_authorized": False,
            "resume_authorized": False,
            "merge_deploy_authorized": False,
        }

    # A verified patch is staged for a PR, not applied to main or auto-resumed.
    # Queue refill already treats resume_requires_review as ineligible.
    from scripts.recovery_ai import RecoveryStore
    store = RecoveryStore(state_file)
    store.request_resume_review_for_goal_hold(task_id, cause_fixed=True)
    return {
        "status": "REPAIR_VERIFIED",
        "reason_code": "one_shot_patch_verified_review_required",
        "task_id": task_id,
        "changed_paths": result.get("changed_paths", []),
        "recovery_state_review_required": True,
        "hold_clear_authorized": False,
        "resume_authorized": False,
        "merge_deploy_authorized": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--recovery-state", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    from scripts.loop_self_heal_dispatch import maybe_run_repair
    result = run_recovery(
        args.results, args.recovery_state, args.catalog,
        env=__import__("os").environ,
        repo_root=args.repo_root,
        repair_runner=maybe_run_repair,
    )
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("status") in {"SKIPPED", "REPAIR_VERIFIED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
