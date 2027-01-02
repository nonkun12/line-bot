"""Confirm one pending Recovery AI resume review in durable loop state."""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from pathlib import Path

from scripts.recovery_ai import RecoveryStateError, RecoveryStore


def confirm_in_durable_state(
    state_path: str | Path,
    task_id: str,
    recovery_state_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
    *,
    repair_sha: str,
    failure_run_id: int,
    pytest_run_id: int,
    rea_run_id: int,
    complete_task: bool = False,
    verified_evidence_path: str | Path | None = None,
    rea_receipt_path: str | Path | None = None,
) -> None:
    if (not isinstance(repair_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", repair_sha)
            or any(type(value) is not int or value < 1 for value in
                   (failure_run_id, pytest_run_id, rea_run_id))
            or len({failure_run_id, pytest_run_id, rea_run_id}) != 3
            or type(complete_task) is not bool):
        raise RecoveryStateError("verified resume evidence identifiers invalid")
    review_only = task_id == "review-coverage-gap-d899162953"
    if review_only and complete_task:
        raise RecoveryStateError("review-only task cannot be completed or resumed")
    if complete_task and task_id != "review-coverage-gap-f421571328":
        raise RecoveryStateError("completion is not enabled for this task")
    verified_evidence = None
    if complete_task or review_only:
        if verified_evidence_path is None:
            raise RecoveryStateError("verified evidence receipt is required for completion")
        try:
            verified_evidence = json.loads(Path(verified_evidence_path).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RecoveryStateError("verified evidence receipt is unreadable") from exc
        if (
            not isinstance(verified_evidence, dict)
            or verified_evidence.get("status") != "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
            or verified_evidence.get("task_id") != task_id
            or verified_evidence.get("repair_sha") != repair_sha
            or verified_evidence.get("failure_run_id") != failure_run_id
            or verified_evidence.get("pytest_run_id") != pytest_run_id
            or verified_evidence.get("rea_run_id") != rea_run_id
            or any(verified_evidence.get(key) is not False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized",
                "recovery_ai_resume_authorized", "merge_deploy_authorized",
            ))
        ):
            raise RecoveryStateError("verified evidence receipt does not match review/completion request")
        if rea_receipt_path is None:
            raise RecoveryStateError("independent REA receipt is required for completion")
        try:
            rea_receipt = json.loads(Path(rea_receipt_path).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RecoveryStateError("independent REA receipt is unreadable") from exc
        diff_sha = rea_receipt.get("rea_diff_sha256") if isinstance(rea_receipt, dict) else None
        if (
            not isinstance(rea_receipt, dict)
            or rea_receipt.get("schema_version") != 2
            or rea_receipt.get("run_id") != rea_run_id
            or rea_receipt.get("verified_sha") != repair_sha
            or rea_receipt.get("test_outcome") != "SUCCESS"
            or rea_receipt.get("identity_outcome") != "SUCCESS"
            or rea_receipt.get("rea_finding_count") != 0
            or rea_receipt.get("risk") != "LOW"
            or not isinstance(diff_sha, str)
            or re.fullmatch(r"[0-9a-f]{64}", diff_sha) is None
            or any(rea_receipt.get(key) is not False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized",
                "recovery_ai_resume_authorized", "merge_deploy_authorized",
            ))
        ):
            raise RecoveryStateError("independent REA receipt is not clean and SHA-bound")
    path = Path(state_path)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RecoveryStateError("durable loop state unreadable") from exc
    if not isinstance(state, dict):
        raise RecoveryStateError("durable loop state schema invalid")
    recovery = state.get("recovery_ai")
    if (
        not isinstance(recovery, dict)
        or recovery.get("schema_version") != 1
        or not isinstance(recovery.get("tasks"), dict)
        or "checkpoint" not in recovery
    ):
        raise RecoveryStateError("durable Recovery AI state invalid")

    # A Goal Autopilot HELD task is reconciled only when its exact approved
    # catalog definition and execution authorization still match. Recovery-only
    # tasks without a matching Goal record retain the existing behavior.
    goal = state.get("goal_autopilot")
    goal_record = None
    if isinstance(goal, dict) and isinstance(goal.get("tasks"), list):
        goal_matches = [item for item in goal["tasks"]
                        if isinstance(item, dict) and item.get("task_id") == task_id]
        if goal_matches:
            if (len(goal_matches) != 1 or goal.get("goal_id") != "distributed-loop-main-goal-v1"
                    or catalog_path is None):
                raise RecoveryStateError("Goal Autopilot resume identity is invalid")
            goal_record = goal_matches[0]
            if review_only:
                raise RecoveryStateError("review-only task must not have a Goal Autopilot execution record")
            try:
                catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RecoveryStateError("approved task catalog unreadable") from exc
            catalog_tasks = catalog.get("tasks") if isinstance(catalog, dict) else None
            catalog_matches = [item for item in catalog_tasks
                               if isinstance(item, dict) and item.get("id") == task_id] if isinstance(catalog_tasks, list) else []
            if (len(catalog_matches) != 1 or catalog_matches[0].get("execution_approved") is not True
                    or goal_record.get("status") not in {"HELD", "PENDING"}
                    or goal_record.get("execution_authorized") is not True
                    or goal_record.get("instruction") != catalog_matches[0].get("instruction")
                    or goal_record.get("allowed_paths") != catalog_matches[0].get("allowed_paths")):
                raise RecoveryStateError("Goal Autopilot task is not exactly approved for resume")

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_recovery = None
    temp_state = None
    temp_local_recovery = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temp_recovery = handle.name
            json.dump(recovery, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        store = RecoveryStore(temp_recovery)
        current_record = recovery.get("tasks", {}).get(task_id)
        if not isinstance(current_record, dict):
            raise ValueError("task must be explicitly resumed before review")
        if review_only:
            if (current_record.get("held") is not True
                    or current_record.get("resume_requires_review", False) is not False
                    or current_record.get("owner_review_state") != "OWNER_REVIEWED"
                    or current_record.get("owner_reviewed_repair_sha") != repair_sha):
                raise RecoveryStateError("exact owner review receipt is missing while task remains held")
            updated_recovery = json.loads(json.dumps(recovery))
        elif current_record.get("held") is True:
            # A held task may enter the review transition only when the caller
            # supplied the complete, independently verified completion proof.
            # The workflow separately requires the owner's cause-fixed command.
            if not complete_task or verified_evidence is None:
                raise RecoveryStateError("held task requires verified owner-reviewed completion evidence")
            store.resume_held_task(task_id, cause_fixed=True)
            store.confirm_resume_review(task_id, reviewed=True)
            updated_recovery = json.loads(
                Path(temp_recovery).read_text(encoding="utf-8")
            )
        elif current_record.get("resume_requires_review") is True:
            store.confirm_resume_review(task_id, reviewed=True)
            updated_recovery = json.loads(
                Path(temp_recovery).read_text(encoding="utf-8")
            )
        elif (current_record.get("resume_requires_review") is False
              and isinstance(current_record.get("resume_reviewed_at"), str)
              and current_record.get("resume_reviewed_at")
              and "resume_reviewed_evidence_status" not in current_record):
            # Backfill verified proof for a review already completed before this
            # evidence-binding field existed; preserve the original review time.
            updated_recovery = json.loads(json.dumps(recovery))
        else:
            raise RecoveryStateError("task is not pending review or eligible for evidence backfill")
        reviewed_record = updated_recovery["tasks"].get(task_id)
        if not isinstance(reviewed_record, dict):
            raise RecoveryStateError("reviewed Recovery AI task record missing")
        if review_only:
            reviewed_record.update({
                "owner_review_evidence_status": "VERIFIED",
                "owner_reviewed_repair_sha": repair_sha,
                "owner_reviewed_failure_run_id": failure_run_id,
                "owner_reviewed_pytest_run_id": pytest_run_id,
                "owner_reviewed_rea_run_id": rea_run_id,
            })
        else:
            reviewed_record.update({
                "resume_reviewed_evidence_status": "VERIFIED",
                "resume_reviewed_repair_sha": repair_sha,
                "resume_reviewed_failure_run_id": failure_run_id,
                "resume_reviewed_pytest_run_id": pytest_run_id,
                "resume_reviewed_rea_run_id": rea_run_id,
            })
        Path(temp_recovery).write_text(
            json.dumps(updated_recovery, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        state["recovery_ai"] = updated_recovery
        if goal_record is not None and not review_only:
            if complete_task:
                if task_id != "review-coverage-gap-f421571328":
                    raise RecoveryStateError("completion is not enabled for this task")
                reviewed_record = updated_recovery["tasks"][task_id]
                independent = reviewed_record.get("independent_verification")
                if (
                    not isinstance(independent, dict)
                    or independent.get("status") != "VERIFIED_PENDING_REVIEW"
                    or independent.get("candidate_branch") != f"rea-candidate/{failure_run_id}"
                    or independent.get("candidate_sha") != repair_sha
                    or type(independent.get("verification_run_id")) is not int
                    or independent.get("verification_run_id") < 1
                    or any(independent.get(key) is not False for key in (
                        "execution_authorized", "patch_authorized", "hold_clear_authorized",
                        "recovery_ai_resume_authorized", "merge_deploy_authorized",
                    ))
                    or reviewed_record.get("held") is not False
                    or reviewed_record.get("resume_requires_review") is not False
                    or reviewed_record.get("resume_reviewed_evidence_status") != "VERIFIED"
                    or reviewed_record.get("resume_reviewed_repair_sha") != repair_sha
                    or reviewed_record.get("resume_reviewed_failure_run_id") != failure_run_id
                    or reviewed_record.get("resume_reviewed_pytest_run_id") != pytest_run_id
                    or reviewed_record.get("resume_reviewed_rea_run_id") != rea_run_id
                    or verified_evidence.get("failure_fingerprint") != reviewed_record.get("last_fingerprint")
                ):
                    raise RecoveryStateError("exact reviewed candidate evidence is required for completion")
                completed = state.get("completed")
                if not isinstance(completed, list) or any(not isinstance(item, str) for item in completed):
                    raise RecoveryStateError("durable completed-task ledger is invalid")
                independent["verification_run_id"] = rea_run_id
                reviewed_record["consecutive_failures"] = 0
                goal_record["status"] = "COMPLETED"
                goal_record["task_completed"] = True
                goal_record["completion_evidence"] = {
                    "source_run_id": failure_run_id,
                    "candidate_sha": repair_sha,
                    "pytest_run_id": pytest_run_id,
                    "rea_run_id": rea_run_id,
                    "rea_status": "PASS",
                    "rea_finding_count": rea_receipt["rea_finding_count"],
                    "rea_risk": rea_receipt["risk"],
                    "rea_diff_sha256": diff_sha,
                    "human_reviewed": True,
                    "merge_deploy_authorized": False,
                }
                if task_id not in completed:
                    completed.append(task_id)
            elif goal_record.get("status") == "HELD":
                # Reconcile only this task; preserve an already-PENDING record.
                # Never enqueue or execute from review confirmation.
                goal_record["status"] = "PENDING"

        if recovery_state_path is not None:
            recovery_path = Path(recovery_state_path)
            try:
                current_recovery = json.loads(recovery_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RecoveryStateError("local Recovery AI state unreadable") from exc
            if current_recovery != recovery:
                raise RecoveryStateError("local and durable Recovery AI state mismatch")
            recovery_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=recovery_path.parent, delete=False
            ) as handle:
                temp_local_recovery = handle.name
                json.dump(updated_recovery, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_local_recovery, recovery_path)
            temp_local_recovery = None

        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temp_state = handle.name
            json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_state, path)
        temp_state = None

        # Verify the persisted value, not merely the in-memory mutation.
        durable = json.loads(path.read_text(encoding="utf-8"))
        status = durable["recovery_ai"]["tasks"].get(task_id)
        if review_only:
            if (not isinstance(status, dict)
                    or status.get("held") is not True
                    or status.get("resume_requires_review", False) is not False
                    or status.get("owner_review_state") != "OWNER_REVIEWED"
                    or status.get("owner_review_evidence_status") != "VERIFIED"
                    or status.get("owner_reviewed_repair_sha") != repair_sha
                    or status.get("owner_reviewed_failure_run_id") != failure_run_id
                    or status.get("owner_reviewed_pytest_run_id") != pytest_run_id
                    or status.get("owner_reviewed_rea_run_id") != rea_run_id):
                raise RecoveryStateError("owner review-only read-back verification failed")
        elif (
            not isinstance(status, dict)
            or status.get("held") is not False
            or status.get("resume_requires_review") is not False
            or not isinstance(status.get("resume_reviewed_at"), str)
            or not status["resume_reviewed_at"]
            or status.get("resume_reviewed_evidence_status") != "VERIFIED"
            or status.get("resume_reviewed_repair_sha") != repair_sha
            or status.get("resume_reviewed_failure_run_id") != failure_run_id
            or status.get("resume_reviewed_pytest_run_id") != pytest_run_id
            or status.get("resume_reviewed_rea_run_id") != rea_run_id
        ):
            raise RecoveryStateError("resume review read-back verification failed")
        if goal_record is not None and not review_only:
            durable_goal = durable.get("goal_autopilot")
            durable_tasks = durable_goal.get("tasks") if isinstance(durable_goal, dict) else None
            matches = [item for item in durable_tasks if isinstance(item, dict)
                       and item.get("task_id") == task_id] if isinstance(durable_tasks, list) else []
            if len(matches) != 1:
                raise RecoveryStateError("Goal Autopilot task read-back verification failed")
            if complete_task:
                evidence = matches[0].get("completion_evidence")
                if (
                    matches[0].get("status") != "COMPLETED"
                    or matches[0].get("task_completed") is not True
                    or task_id not in durable.get("completed", [])
                    or not isinstance(evidence, dict)
                    or evidence.get("source_run_id") != failure_run_id
                    or evidence.get("candidate_sha") != repair_sha
                    or evidence.get("pytest_run_id") != pytest_run_id
                    or evidence.get("rea_run_id") != rea_run_id
                    or evidence.get("rea_status") != "PASS"
                    or evidence.get("rea_finding_count") != 0
                    or evidence.get("rea_risk") != "LOW"
                    or not isinstance(evidence.get("rea_diff_sha256"), str)
                    or re.fullmatch(r"[0-9a-f]{64}", evidence["rea_diff_sha256"]) is None
                    or evidence.get("human_reviewed") is not True
                    or evidence.get("merge_deploy_authorized") is not False
                ):
                    raise RecoveryStateError("Goal Autopilot completion read-back verification failed")
            elif matches[0].get("status") != "PENDING":
                raise RecoveryStateError("Goal Autopilot resume read-back verification failed")
    finally:
        for candidate in (temp_recovery, temp_state, temp_local_recovery):
            if candidate:
                try:
                    os.unlink(candidate)
                except OSError:
                    pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--recovery-state-file")
    parser.add_argument("--catalog-file")
    parser.add_argument("--repair-sha", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--pytest-run-id", required=True, type=int)
    parser.add_argument("--rea-run-id", required=True, type=int)
    parser.add_argument("--complete-task", choices=("true", "false"), default="false")
    parser.add_argument("--verified-evidence")
    parser.add_argument("--rea-receipt")
    args = parser.parse_args()
    try:
        confirm_in_durable_state(
            args.state_file, args.task_id, args.recovery_state_file,
            getattr(args, "catalog_file", None), repair_sha=args.repair_sha,
            failure_run_id=args.failure_run_id, pytest_run_id=args.pytest_run_id,
            rea_run_id=args.rea_run_id,
            complete_task=args.complete_task == "true",
            verified_evidence_path=args.verified_evidence,
            rea_receipt_path=args.rea_receipt,
        )
    except (RecoveryStateError, ValueError) as exc:
        print(f"Recovery AI resume review blocked: {type(exc).__name__}")
        return 1
    print("Recovery AI resume review confirmed and durable read-back verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
