from __future__ import annotations

import json

from scripts.rea_task_finalization import finalize_provisional_task
from scripts.recovery_ai import RecoveryStore


BASE = "a" * 40
HEAD = "b" * 40
TASK = "task-rea-001"


def _row():
    return {
        "task_id": TASK,
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "base_sha": BASE,
        "produced_sha": HEAD,
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "rea_artifact": {
            "status": "HOLD",
            "reason_code": "verification_incomplete",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "recovery_ai": {
            "recorded": False,
            "status": "PROVISIONAL",
            "reason": "awaiting_exact_independent_verification",
        },
        "control_tower": {
            "recorded": False,
            "orchestration": {
                "phase": "PROVISIONAL",
                "allow_continue": False,
                "repair_executed": False,
            },
        },
    }


def _verification():
    return {
        "status": "VERIFIED_PENDING_REVIEW",
        "reason_code": "exact_sha_verification_passed_review_required",
        "candidate_sha": HEAD,
        "candidate_branch": "rea-candidate/123",
        "verification_run_id": 456,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }


def _write_inputs(tmp_path, verification=None):
    provisional = tmp_path / "minimal-autonomous-loop.jsonl"
    provisional.write_text(json.dumps(_row()) + "\n", encoding="utf-8")
    marker_path = tmp_path / "rea-provisional-finalization.json"
    marker_path.write_text(json.dumps({
        "task_id": TASK, "base_sha": BASE, "produced_sha": HEAD,
        "finalization_state": "PROVISIONAL",
    }), encoding="utf-8")
    verification_path = tmp_path / "verification.json"
    if verification is not None:
        verification_path.write_text(json.dumps(verification), encoding="utf-8")
    state_path = tmp_path / "recovery-ai-state.json"
    RecoveryStore(state_path).ensure_initialized()
    return provisional, verification_path, state_path, marker_path


def test_exact_verifier_and_guard_finalize_only_to_pending_human_review(tmp_path):
    provisional, verification_path, state_path, marker_path = _write_inputs(tmp_path, _verification())
    result = finalize_provisional_task(
        provisional, verification_path, state_path,
        tmp_path / "control-tower.jsonl",
        wait_outcome="success", guard_outcome="success", marker_path=marker_path,
    )
    row = json.loads(provisional.read_text(encoding="utf-8"))
    recovery = RecoveryStore(state_path).task_status(TASK)

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["task_completed"] is False
    assert result["completion_authorized"] is False
    assert row["status"] == "BLOCKED"
    assert row["finalization_state"] == "FINALIZED_PENDING_REVIEW"
    assert row["independent_verification"]["candidate_sha"] == HEAD
    assert row["independent_verification"]["verification_run_id"] == 456
    assert recovery["held"] is True
    assert recovery["independent_verification"]["status"] == "VERIFIED_PENDING_REVIEW"
    assert recovery["independent_verification"]["hold_clear_authorized"] is False
    assert row["control_tower"]["orchestration"]["allow_continue"] is False


def test_failed_or_timed_out_verifier_finalizes_blocked_and_creates_hold(tmp_path):
    provisional, verification_path, state_path, marker_path = _write_inputs(
        tmp_path, {"status": "BLOCKED", "reason_code": "verifier_completion_timeout"}
    )
    result = finalize_provisional_task(
        provisional, verification_path, state_path,
        tmp_path / "control-tower.jsonl",
        wait_outcome="failure", guard_outcome="skipped", marker_path=marker_path,
    )
    row = json.loads(provisional.read_text(encoding="utf-8"))
    recovery = RecoveryStore(state_path).task_status(TASK)

    assert result["status"] == "BLOCKED"
    assert result["task_completed"] is False
    assert row["status"] == "BLOCKED"
    assert row["finalization_state"] == "FINALIZED_BLOCKED"
    assert "independent_verification" not in row
    assert recovery["held"] is True
    assert "last_success_evidence" not in recovery


def test_exact_sha_mismatch_stays_blocked_even_when_steps_report_success(tmp_path):
    verification = {**_verification(), "candidate_sha": BASE}
    provisional, verification_path, state_path, marker_path = _write_inputs(tmp_path, verification)
    result = finalize_provisional_task(
        provisional, verification_path, state_path,
        tmp_path / "control-tower.jsonl",
        wait_outcome="success", guard_outcome="success", marker_path=marker_path,
    )

    assert result["status"] == "BLOCKED"
    assert result["task_completed"] is False
    assert RecoveryStore(state_path).task_status(TASK)["held"] is True


def test_stop_or_global_hold_guard_failure_stays_blocked(tmp_path):
    provisional, verification_path, state_path, marker_path = _write_inputs(tmp_path, _verification())
    result = finalize_provisional_task(
        provisional, verification_path, state_path,
        tmp_path / "control-tower.jsonl",
        wait_outcome="success", guard_outcome="failure", marker_path=marker_path,
    )

    assert result["status"] == "BLOCKED"
    assert result["task_completed"] is False
    assert RecoveryStore(state_path).task_status(TASK)["held"] is True


def test_missing_verifier_artifact_stays_blocked_and_does_not_clear_hold(tmp_path):
    provisional, verification_path, state_path, marker_path = _write_inputs(tmp_path)
    result = finalize_provisional_task(
        provisional, verification_path, state_path,
        tmp_path / "control-tower.jsonl",
        wait_outcome="success", guard_outcome="success", marker_path=marker_path,
    )

    assert result["status"] == "BLOCKED"
    assert RecoveryStore(state_path).task_status(TASK)["held"] is True
