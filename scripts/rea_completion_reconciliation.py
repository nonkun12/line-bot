"""Reconcile provisional REA HOLD evidence after exact independent verification.

A successful verifier is not task completion: it only advances the evidence phase
to VERIFIED_PENDING_REVIEW. Recovery AI HOLD and all authority flags remain intact.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


def reconcile(provisional_rows: object, verification: object) -> dict[str, Any]:
    """Validate one provisional task and return a non-authoritative review state."""
    blocked = {
        "status": "BLOCKED",
        "reason_code": "provisional_or_verification_evidence_invalid",
        "task_completed": False,
        "completion_authorized": False,
        "human_review_required": True,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    if not isinstance(provisional_rows, list) or len(provisional_rows) != 1:
        return {**blocked, "reason_code": "exactly_one_provisional_task_required"}
    row = provisional_rows[0]
    if not isinstance(row, dict):
        return blocked
    task_id = row.get("task_id")
    base_sha, produced_sha = row.get("base_sha"), row.get("produced_sha")
    rea = row.get("rea_artifact")
    recovery = row.get("recovery_ai")
    control_tower = row.get("control_tower")
    orchestration = control_tower.get("orchestration") if isinstance(control_tower, dict) else None
    provisional = row.get("provisional") is True
    legacy_preverified_hold = (
        isinstance(recovery, dict) and recovery.get("recorded") is True
        and recovery.get("status") == "BLOCKED"
        and isinstance(control_tower, dict) and control_tower.get("recorded") is True
        and isinstance(orchestration, dict) and orchestration.get("phase") == "STOP"
        and orchestration.get("allow_continue") is False
    )
    clean_provisional = (
        provisional
        and isinstance(recovery, dict) and recovery.get("recorded") is False
        and recovery.get("status") == "PENDING_VERIFICATION"
        and isinstance(control_tower, dict) and control_tower.get("recorded") is False
    )
    if (
        not isinstance(task_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,99}", task_id)
        or row.get("status") != "BLOCKED"
        or row.get("failure_reason") != "rea_artifact_hold"
        or type(row.get("exit_code")) is not int or row.get("exit_code") != 1
        or not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
        or not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha)
        or base_sha == produced_sha
        or not isinstance(rea, dict) or rea.get("status") != "HOLD"
        or rea.get("reason_code") != "verification_incomplete"
        or not (clean_provisional or legacy_preverified_hold)
    ):
        return blocked

    if any(rea.get(key) is not False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
    )):
        return {**blocked, "reason_code": "provisional_authority_violation"}
    if not isinstance(verification, dict):
        return {**blocked, "reason_code": "verification_evidence_missing"}
    if (
        verification.get("status") != "VERIFIED_PENDING_REVIEW"
        or verification.get("candidate_sha") != produced_sha
        or not isinstance(verification.get("candidate_branch"), str)
        or not verification["candidate_branch"].startswith("rea-candidate/")
        or type(verification.get("verification_run_id")) is not int
        or verification["verification_run_id"] <= 0
        or any(verification.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "merge_deploy_authorized", "recovery_ai_resume_authorized"
        ))
    ):
        return {**blocked, "reason_code": "independent_verification_not_reviewable"}

    # Join verifier evidence to the same task record without rewriting BLOCKED.
    task_evidence = dict(row)
    task_evidence["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": produced_sha,
        "candidate_branch": verification["candidate_branch"],
        "verification_run_id": verification["verification_run_id"],
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    task_evidence["review_state"] = "HUMAN_REVIEW_REQUIRED"
    return {
        "schema_version": 1,
        "status": "VERIFIED_PENDING_REVIEW",
        "reason_code": "independent_verification_passed_human_review_required",
        "task_id": task_id,
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "verification_run_id": verification["verification_run_id"],
        "candidate_branch": verification["candidate_branch"],
        "task_completed": False,
        "completion_authorized": False,
        "human_review_required": True,
        "recovery_ai_status": recovery["status"],
        "recovery_ai_hold_preserved": True,
        "recovery_ai_evidence": dict(recovery),
        "control_tower_stop_preserved": True,
        "task_evidence": task_evidence,
        "recovery_ai_resume_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }


def persist_pending_review(
    provisional_path: str | Path,
    verification: object,
    recovery_state_path: str | Path,
) -> dict[str, Any]:
    """Join exact verifier evidence into the same task row and held Recovery record."""
    source = Path(provisional_path)
    rows = [
        json.loads(line)
        for line in source.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    result = reconcile(rows, verification)
    if result.get("status") != "VERIFIED_PENDING_REVIEW":
        return result

    task_evidence = result.get("task_evidence")
    if not isinstance(task_evidence, dict):
        raise ValueError("reconciled task evidence is missing")
    verification_evidence = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": result["produced_sha"],
        "candidate_branch": result["candidate_branch"],
        "verification_run_id": result["verification_run_id"],
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    from scripts.recovery_ai import RecoveryStore

    persisted = RecoveryStore(recovery_state_path).record_independent_verification_pending_review(
        result["task_id"], evidence=verification_evidence
    )
    recovery_evidence = task_evidence.get("recovery_ai")
    if not isinstance(recovery_evidence, dict):
        raise ValueError("provisional Recovery AI evidence is missing")
    updated_recovery = {**recovery_evidence, "independent_verification": persisted}
    task_evidence["recovery_ai"] = updated_recovery
    task_evidence["independent_verification"] = persisted
    task_evidence["review_state"] = "HUMAN_REVIEW_REQUIRED"
    result["recovery_ai_evidence"] = updated_recovery
    result["recovery_ai_verification_recorded"] = True

    # Preserve the provisional BLOCKED status and exit code; only attach evidence.
    payload = json.dumps(task_evidence, ensure_ascii=False, sort_keys=True) + "\n"
    temporary = source.with_name(source.name + ".verified.tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(source)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provisional", required=True)
    parser.add_argument("--verification", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--recovery-state", required=True)
    args = parser.parse_args()
    try:
        verification = json.loads(Path(args.verification).read_text(encoding="utf-8"))
        result = persist_pending_review(args.provisional, verification, args.recovery_state)
    except Exception as exc:
        result = {
            "status": "BLOCKED",
            "reason_code": "reconciliation_input_error",
            "error_type": type(exc).__name__,
            "task_completed": False,
            "completion_authorized": False,
            "human_review_required": True,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print("REA_TASK_RECONCILIATION=" + result["status"])
    print("REA_TASK_RECONCILIATION_REASON=" + result["reason_code"])
    return 0 if result["status"] == "VERIFIED_PENDING_REVIEW" else 1


if __name__ == "__main__":
    raise SystemExit(main())
