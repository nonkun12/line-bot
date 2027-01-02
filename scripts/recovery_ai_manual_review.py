"""Explicit, owner-gated review for one previously approved refill test task."""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from pathlib import Path

from scripts.recovery_ai import RecoveryStore, utc_now

TASK_ID = "loop-refill-empty-catalog-next-safe-test-20261023"
REVIEW_TARGETS = {
    TASK_ID: ["tests/test_autonomous_task_refill.py"],
    "review-coverage-gap-d899162953": ["tests/test_self_improvement_state.py"],
    "render-client-service-readiness-deadline-timeout-20261231": ["tests/test_render_client.py"],
    "review-coverage-gap-f421571328": ["tests/test_universal_app_builder.py"],
}
REVIEW_EVIDENCE = {
    "review-coverage-gap-f421571328": {
        "status": "VERIFIED_PENDING_REVIEW",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    },
}
REVIEW_FAILURE_CATEGORIES = {
    "review-coverage-gap-d899162953": "invalid_task",
}
REVIEW_FAILURE_CODES = {
    "review-coverage-gap-d899162953": "deterministic_anchor_not_unique",
}
OWNER = "nonkun12"


def review_held_catalog_task(
    state_path: str | Path,
    catalog_path: str | Path,
    task_id: str,
    *,
    actor: str,
    cause_fixed: bool,
    reviewed: bool,
    repair_sha: str | None = None,
) -> dict:
    """Record exact owner review; execution/resume authority remains separate."""
    if actor != OWNER:
        raise ValueError("manual Recovery AI review is owner-only")
    if task_id not in REVIEW_TARGETS:
        raise ValueError("task ID is not an explicitly approved review target")
    expected_allowed_paths = REVIEW_TARGETS[task_id]
    if cause_fixed is not True or reviewed is not True:
        raise ValueError("explicit cause-fixed and post-resume review confirmations are required")

    state_file = Path(state_path)
    catalog_file = Path(catalog_path)
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        catalog = json.loads(catalog_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("review state or catalog is unreadable") from exc
    if not isinstance(state, dict) or not isinstance(catalog, dict):
        raise ValueError("review state or catalog root is invalid")

    tasks = catalog.get("tasks")
    matches = [item for item in tasks if isinstance(item, dict) and item.get("id") == task_id] if isinstance(tasks, list) else []
    if len(matches) != 1:
        raise ValueError("exact catalog task is missing or duplicated")
    task = matches[0]
    review_only = task_id == "review-coverage-gap-d899162953"
    if task.get("allowed_paths") != expected_allowed_paths:
        raise ValueError("catalog approval: exact test path does not match")
    if review_only:
        if task.get("execution_approved") is not False:
            raise ValueError("catalog approval: review-only task must remain execution-unapproved")
    elif task.get("execution_approved") is not True:
        raise ValueError("catalog execution approval is required")

    recovery = state.get("recovery_ai")
    records = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = records.get(task_id) if isinstance(records, dict) else None
    expected_review_evidence = REVIEW_EVIDENCE.get(task_id)
    independent = record.get("independent_verification") if isinstance(record, dict) else None
    if expected_review_evidence is None:
        expected_category = REVIEW_FAILURE_CATEGORIES.get(task_id, "unknown")
        expected_failure_code = REVIEW_FAILURE_CODES.get(task_id)
        failure_history_matches = (
            record.get("last_category") == expected_category
            and record.get("same_fingerprint_attempts") == 1
            and (
                expected_failure_code is None
                or record.get("last_failure_code") == expected_failure_code
            )
        ) if isinstance(record, dict) else False
        independent_evidence_matches = True
    else:
        attempts = record.get("same_fingerprint_attempts") if isinstance(record, dict) else None
        fingerprints = record.get("fingerprints") if isinstance(record, dict) else None
        last_fingerprint = record.get("last_fingerprint") if isinstance(record, dict) else None
        failure_history_matches = (
            record.get("last_category") == "invalid_evidence"
            and type(attempts) is int
            and attempts >= 4
            and isinstance(fingerprints, list)
            and attempts <= len(fingerprints)
            and isinstance(last_fingerprint, str)
            and all(item == last_fingerprint for item in fingerprints[-attempts:])
            and record.get("review_state") in {"HUMAN_REVIEW_REQUIRED", "OWNER_REVIEWED"}
        ) if isinstance(record, dict) else False
        independent_evidence_matches = (
            isinstance(independent, dict)
            and isinstance(repair_sha, str)
            and re.fullmatch(r"[0-9a-f]{40}", repair_sha) is not None
            and independent.get("status") == expected_review_evidence["status"]
            and isinstance(independent.get("candidate_branch"), str)
            and re.fullmatch(r"rea-candidate/[0-9]{1,20}", independent["candidate_branch"]) is not None
            and independent.get("candidate_sha") == repair_sha
            and type(independent.get("verification_run_id")) is int
            and independent["verification_run_id"] > 0
            and all(
                independent.get(key) is False
                for key in (
                    "execution_authorized",
                    "patch_authorized",
                    "hold_clear_authorized",
                    "recovery_ai_resume_authorized",
                    "merge_deploy_authorized",
                )
            )
        )
    if (
        not isinstance(recovery, dict)
        or type(recovery.get("schema_version")) is not int
        or recovery.get("schema_version") != 1
        or not isinstance(records, dict)
        or not isinstance(record, dict)
        or not failure_history_matches
        or record.get("last_decision_action", "HOLD") != "HOLD"
        or record.get("resume_requires_review", False) is not False
        or not independent_evidence_matches
        or type(record.get("same_fingerprint_attempts")) is not int
        or not isinstance(record.get("last_fingerprint"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["last_fingerprint"])
        or not isinstance(record.get("fingerprints"), list)
        or not record["fingerprints"]
        or not all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in record["fingerprints"])
        or record["fingerprints"][-1] != record["last_fingerprint"]
        or (
            record.get("held") is not True
            and not (
                record.get("held") is False
                and isinstance(record.get("resumed_at"), str)
                and bool(record.get("resumed_at"))
                and isinstance(record.get("resume_reviewed_at"), str)
                and bool(record.get("resume_reviewed_at"))
            )
        )
    ):
        raise ValueError("durable Recovery AI HOLD/review record does not match the reviewed case")

    if review_only:
        if record.get("held") is not True or record.get("resume_requires_review", False) is not False:
            raise ValueError("review-only task must remain in its original Recovery AI HOLD")
        goal = state.get("goal_autopilot")
        goal_tasks = goal.get("tasks") if isinstance(goal, dict) else []
        if not isinstance(goal_tasks, list):
            raise ValueError("GoalAutopilot task ledger is invalid")
        if any(isinstance(item, dict) and item.get("task_id") == task_id for item in goal_tasks):
            raise ValueError("review-only task must not have a GoalAutopilot execution record")
        if not isinstance(repair_sha, str) or re.fullmatch(r"[0-9a-f]{40}", repair_sha) is None:
            raise ValueError("review-only repair SHA is invalid")
        record["resume_requires_review"] = False
        record["owner_review_state"] = "OWNER_REVIEWED"
        record["owner_reviewed_repair_sha"] = repair_sha
        record["owner_reviewed_at"] = utc_now()
        state["recovery_ai"]["state_updated_at"] = utc_now()
        fd, state_temp_name = tempfile.mkstemp(prefix=".autonomous-loop-state-", dir=str(state_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(state, output, ensure_ascii=False, indent=2)
                output.write("\n")
            os.replace(state_temp_name, state_file)
        except Exception:
            try:
                os.unlink(state_temp_name)
            except OSError:
                pass
            raise
        return dict(record)

    fd, temporary_name = tempfile.mkstemp(prefix="recovery-review-", suffix=".json", dir=str(state_file.parent))
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        temporary.write_text(json.dumps(recovery, ensure_ascii=False), encoding="utf-8")
        if record.get("held") is True:
            store = RecoveryStore(temporary)
            store.resume_held_task(task_id, cause_fixed=True)
            store.confirm_resume_review(task_id, reviewed=True)
            reviewed_recovery = json.loads(temporary.read_text(encoding="utf-8"))
        else:
            # Recovery AI may already be durably resumed while the separate
            # GoalAutopilot ledger is missing its matching reviewed task record.
            reviewed_recovery = json.loads(temporary.read_text(encoding="utf-8"))
        reviewed_record = reviewed_recovery["tasks"][task_id]
        if (
            reviewed_record.get("held") is not False
            or reviewed_record.get("resume_requires_review") is not False
            or not isinstance(reviewed_record.get("resumed_at"), str)
            or not isinstance(reviewed_record.get("resume_reviewed_at"), str)
        ):
            raise ValueError("Recovery AI post-resume review did not persist")
        if expected_review_evidence is not None:
            reviewed_recovery["tasks"][task_id]["review_state"] = "OWNER_REVIEWED"
        state["recovery_ai"] = reviewed_recovery
        state["recovery_ai"]["state_updated_at"] = utc_now()

        goal = state.get("goal_autopilot")
        if goal is not None:
            goal_tasks = goal.get("tasks") if isinstance(goal, dict) else None
            if (
                not isinstance(goal, dict)
                or goal.get("safety_gate") is not True
                or goal.get("kill_switch") is not False
                or not isinstance(goal_tasks, list)
            ):
                raise ValueError("GoalAutopilot state is not safe to reconcile")
            goal_matches = [
                item for item in goal_tasks
                if isinstance(item, dict) and item.get("task_id") == task_id
            ]
            expected_goal_record = {
                "task_id": task_id,
                "status": "PENDING",
                "execution_authorized": True,
                "instruction": task["instruction"],
                "allowed_paths": expected_allowed_paths,
            }
            if len(goal_matches) > 1:
                raise ValueError("duplicate GoalAutopilot task records")
            if goal_matches:
                existing = goal_matches[0]
                expected_held_record = {**expected_goal_record, "status": "HELD"}
                if existing != expected_goal_record and existing != expected_held_record:
                    raise ValueError("existing GoalAutopilot task record does not match exact catalog approval")
                # This owner-confirmed review releases only this exact task's
                # GoalAutopilot HOLD; all other task records remain untouched.
                existing["status"] = "PENDING"
            else:
                # Only the exact owner-reviewed catalog task becomes runnable.
                goal_tasks.append(expected_goal_record)

        fd, state_temp_name = tempfile.mkstemp(prefix=".autonomous-loop-state-", dir=str(state_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(state, output, ensure_ascii=False, indent=2)
                output.write("\n")
            os.replace(state_temp_name, state_file)
        except Exception:
            try:
                os.unlink(state_temp_name)
            except OSError:
                pass
            raise
        return dict(reviewed_record)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--cause-fixed", required=True, choices=("true", "false"))
    parser.add_argument("--reviewed", required=True, choices=("true", "false"))
    parser.add_argument("--repair-sha")
    args = parser.parse_args()
    record = review_held_catalog_task(
        args.state,
        args.catalog,
        args.task_id,
        actor=args.actor,
        cause_fixed=args.cause_fixed == "true",
        reviewed=args.reviewed == "true",
        repair_sha=args.repair_sha,
    )
    print(
        "RECOVERY_AI_MANUAL_REVIEW=PASS "
        f"task_id={args.task_id} held={str(record['held']).lower()} "
        f"resume_requires_review={str(record.get('resume_requires_review', False)).lower()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
