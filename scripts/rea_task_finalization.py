"""Finalize a provisional REA candidate only after exact verification and STOP/HOLD recheck.

A verifier pass advances the evidence to VERIFIED_PENDING_REVIEW. It does not
clear Recovery HOLD, complete the task, resume execution, or grant authority.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any


_FALSE_AUTHORITY = (
    "execution_authorized",
    "patch_authorized",
    "hold_clear_authorized",
    "merge_deploy_authorized",
    "recovery_ai_resume_authorized",
)


def _blocked(reason: str, task_id: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "BLOCKED",
        "reason_code": reason,
        "task_id": task_id,
        "task_completed": False,
        "completion_authorized": False,
        "human_review_required": True,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }


def _load_one_provisional(path: Path, marker_path: Path) -> dict[str, Any]:
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if not isinstance(marker, dict):
        raise ValueError("provisional_marker_invalid")
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("exactly_one_provisional_task_required")
    row = rows[0]
    task_id = row.get("task_id")
    if (
        row.get("finalization_state") != "PROVISIONAL"
        or not isinstance(task_id, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,99}", task_id)
        or row.get("status") != "BLOCKED"
        or row.get("failure_reason") != "rea_artifact_hold"
        or type(row.get("exit_code")) is not int
        or row.get("exit_code") != 1
        or not isinstance(row.get("base_sha"), str)
        or not re.fullmatch(r"[0-9a-f]{40}", row["base_sha"])
        or not isinstance(row.get("produced_sha"), str)
        or not re.fullmatch(r"[0-9a-f]{40}", row["produced_sha"])
        or row["base_sha"] == row["produced_sha"]
        or marker.get("finalization_state") != "PROVISIONAL"
        or marker.get("task_id") != task_id
        or marker.get("base_sha") != row.get("base_sha")
        or marker.get("produced_sha") != row.get("produced_sha")
    ):
        raise ValueError("provisional_task_identity_invalid")
    rea = row.get("rea_artifact")
    if (
        not isinstance(rea, dict)
        or rea.get("status") != "HOLD"
        or rea.get("reason_code") != "verification_incomplete"
        or any(rea.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "merge_deploy_authorized",
        ))
    ):
        raise ValueError("provisional_rea_evidence_invalid")
    recovery = row.get("recovery_ai")
    control_tower = row.get("control_tower")
    if not isinstance(recovery, dict) or recovery.get("recorded") is not False:
        raise ValueError("recovery_ai_was_written_before_verification")
    if not isinstance(control_tower, dict) or control_tower.get("recorded") is not False:
        raise ValueError("control_tower_was_written_before_verification")
    return row


def _verification_passed(
    row: dict[str, Any],
    verification: object,
    *,
    wait_outcome: str,
    guard_outcome: str,
) -> bool:
    if wait_outcome != "success" or guard_outcome != "success":
        return False
    if not isinstance(verification, dict):
        return False
    return bool(
        verification.get("status") == "VERIFIED_PENDING_REVIEW"
        and verification.get("candidate_sha") == row.get("produced_sha")
        and isinstance(verification.get("candidate_branch"), str)
        and re.fullmatch(r"rea-candidate/[0-9]{1,20}", verification["candidate_branch"])
        and type(verification.get("verification_run_id")) is int
        and verification["verification_run_id"] > 0
        and all(verification.get(key) is False for key in _FALSE_AUTHORITY)
    )


def finalize_provisional_task(
    provisional_path: str | Path,
    verification_path: str | Path,
    recovery_state_path: str | Path,
    observation_path: str | Path,
    *,
    wait_outcome: str,
    guard_outcome: str,
    marker_path: str | Path | None = None,
) -> dict[str, Any]:
    """Persist exactly one final BLOCKED/HOLD outcome after the handoff resolves."""
    source = Path(provisional_path)
    marker = Path(marker_path) if marker_path is not None else source.with_name("rea-provisional-finalization.json")
    row = _load_one_provisional(source, marker)
    task_id = row["task_id"]
    verification: object = None
    try:
        verification = json.loads(Path(verification_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        verification = None

    verified = _verification_passed(
        row, verification, wait_outcome=wait_outcome, guard_outcome=guard_outcome
    )
    from scripts.recovery_ai import RecoveryStore

    store = RecoveryStore(recovery_state_path)
    existing = store.task_status(task_id)
    if verified:
        # Independent verification pending human review is not a task failure.
        # Let RecoveryStore create/preserve its dedicated review HOLD below,
        # without incrementing failure counters or fabricating invalid evidence.
        decision_evidence = {
            "action": "HOLD",
            "reason": (
                "existing_hold_preserved"
                if isinstance(existing, dict) and existing.get("held") is True
                else "independent_verification_pending_review"
            ),
            "task_id": task_id,
            "consecutive_failures": (
                existing.get("consecutive_failures", 0)
                if isinstance(existing, dict) else 0
            ),
            "requires_human": True,
        }
    elif existing and existing.get("held") is True:
        decision_evidence = {
            "action": "HOLD",
            "reason": "existing_hold_preserved",
            "task_id": task_id,
            "consecutive_failures": existing.get("consecutive_failures", 0),
            "requires_human": True,
        }
    else:
        decision = store.record_failure(task_id, "invalid_evidence")
        if decision.action not in {"HOLD", "STOP_FAIL_CLOSED"}:
            raise RuntimeError("recovery_hold_finalization_failed")
        decision_evidence = asdict(decision)

    recovery_evidence: dict[str, Any] = {
        "recorded": True,
        "status": "BLOCKED",
        "decision": decision_evidence,
        "verified": False,
    }
    result = _blocked(
        "independent_verification_passed_human_review_required"
        if verified else "independent_verification_or_finalization_guard_blocked",
        task_id,
    )
    if verified:
        assert isinstance(verification, dict)
        verification_evidence = {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": row["produced_sha"],
            "candidate_branch": verification["candidate_branch"],
            "verification_run_id": verification["verification_run_id"],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
        persisted = store.record_independent_verification_pending_review(
            task_id, evidence=verification_evidence
        )
        recovery_evidence["independent_verification"] = persisted
        result.update({
            "status": "VERIFIED_PENDING_REVIEW",
            "reason_code": "independent_verification_passed_human_review_required",
            "base_sha": row["base_sha"],
            "produced_sha": row["produced_sha"],
            "candidate_branch": persisted["candidate_branch"],
            "verification_run_id": persisted["verification_run_id"],
            "recovery_ai_status": "BLOCKED",
            "recovery_ai_hold_preserved": True,
            "control_tower_stop_preserved": True,
        })
        row["independent_verification"] = persisted
        row["review_state"] = "HUMAN_REVIEW_REQUIRED"
    else:
        reason = verification.get("reason_code") if isinstance(verification, dict) else None
        if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,80}", reason):
            result["reason_code"] = reason
        row["finalization_failure_reason"] = result["reason_code"]

    row["recovery_ai"] = recovery_evidence
    row["finalization_state"] = (
        "FINALIZED_PENDING_REVIEW" if verified else "FINALIZED_BLOCKED"
    )
    row["status"] = "BLOCKED"
    row["exit_code"] = 1
    row["failure_reason"] = "rea_artifact_hold"

    from scripts.control_tower_loop_observer import record_loop_observation
    from scripts.control_tower_orchestrator import coordinate_outcome

    observation = record_loop_observation(Path(observation_path), row)
    orchestration = coordinate_outcome({**row, "control_tower": observation})
    row["control_tower"] = {**observation, "orchestration": orchestration}
    if orchestration.get("allow_continue") is not False:
        raise RuntimeError("control_tower_finalization_not_stopped")

    temporary = source.with_name(source.name + ".finalize.tmp")
    temporary.write_text(
        json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, source)
    result["task_evidence"] = row
    result["recovery_ai_evidence"] = recovery_evidence
    result["control_tower_stop_preserved"] = True
    result["recovery_ai_hold_preserved"] = True
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provisional", required=True)
    parser.add_argument("--verification", required=True)
    parser.add_argument("--recovery-state", required=True)
    parser.add_argument("--observation-history", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--wait-outcome", required=True)
    parser.add_argument("--guard-outcome", required=True)
    parser.add_argument("--marker", default="/tmp/rea-provisional-finalization.json")
    args = parser.parse_args()
    try:
        result = finalize_provisional_task(
            args.provisional,
            args.verification,
            args.recovery_state,
            args.observation_history,
            wait_outcome=args.wait_outcome,
            guard_outcome=args.guard_outcome,
            marker_path=args.marker,
        )
    except Exception as exc:
        result = _blocked("finalization_persistence_failed")
        result["status"] = "FINALIZATION_ERROR"
        result["error_type"] = type(exc).__name__
    Path(args.output).write_text(
        json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print("REA_TASK_FINALIZATION=" + result["status"])
    print("REA_TASK_FINALIZATION_REASON=" + result["reason_code"])
    return 0 if result["status"] in {"BLOCKED", "VERIFIED_PENDING_REVIEW"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
