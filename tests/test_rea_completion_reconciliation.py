from scripts.rea_completion_reconciliation import persist_pending_review, reconcile
from scripts.recovery_ai import RecoveryStore


SHA_BASE = "a" * 40
SHA_HEAD = "b" * 40


def _row():
    return {
        "task_id": "task-rea-001",
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "base_sha": SHA_BASE,
        "produced_sha": SHA_HEAD,
        "rea_artifact": {
            "status": "HOLD",
            "reason_code": "verification_incomplete",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "recovery_ai": {"recorded": True, "status": "BLOCKED"},
        "control_tower": {
            "recorded": True,
            "orchestration": {"phase": "STOP", "allow_continue": False},
        },
    }


def _verification():
    return {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": SHA_HEAD,
        "candidate_branch": "rea-candidate/123",
        "verification_run_id": 123,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }


def test_successful_verification_only_advances_to_pending_review():
    result = reconcile([_row()], _verification())
    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["task_completed"] is False
    assert result["completion_authorized"] is False
    assert result["human_review_required"] is True
    assert result["recovery_ai_hold_preserved"] is True
    assert result["recovery_ai_resume_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_verifier_is_joined_to_same_run_task_and_recovery_evidence():
    row = _row()
    result = reconcile([row], _verification())
    evidence = result["task_evidence"]
    assert evidence["task_id"] == row["task_id"]
    assert evidence["status"] == "BLOCKED"
    assert evidence["failure_reason"] == "rea_artifact_hold"
    assert evidence["independent_verification"]["candidate_sha"] == SHA_HEAD
    assert evidence["independent_verification"]["verification_run_id"] == 123
    assert evidence["review_state"] == "HUMAN_REVIEW_REQUIRED"
    assert result["recovery_ai_status"] == "BLOCKED"
    assert result["recovery_ai_evidence"] == row["recovery_ai"]
    assert result["control_tower_stop_preserved"] is True
    assert evidence["independent_verification"]["hold_clear_authorized"] is False


def test_wrong_candidate_sha_fails_closed():
    verification = {**_verification(), "candidate_sha": SHA_BASE}
    result = reconcile([_row()], verification)
    assert result["status"] == "BLOCKED"
    assert result["task_completed"] is False


def test_verification_cannot_grant_resume_or_hold_clear():
    verification = {**_verification(), "recovery_ai_resume_authorized": True}
    result = reconcile([_row()], verification)
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "independent_verification_not_reviewable"


def test_missing_or_ambiguous_provisional_task_fails_closed():
    assert reconcile([], _verification())["status"] == "BLOCKED"
    assert reconcile([_row(), _row()], _verification())["status"] == "BLOCKED"


def test_non_provisional_task_cannot_be_reconciled_as_verified():
    row = _row()
    row["status"] = "PASS"
    result = reconcile([row], _verification())
    assert result["status"] == "BLOCKED"


def test_persist_pending_review_updates_same_task_row_and_keeps_recovery_hold(tmp_path):
    provisional = tmp_path / "minimal-autonomous-loop.jsonl"
    state_path = tmp_path / "recovery-ai-state.json"
    provisional.write_text(__import__("json").dumps(_row()) + "\n", encoding="utf-8")
    store = RecoveryStore(state_path)
    decision = store.record_failure("task-rea-001", "invalid_evidence")
    assert decision.action == "HOLD"

    result = persist_pending_review(provisional, _verification(), state_path)
    row = __import__("json").loads(provisional.read_text(encoding="utf-8"))
    recovery_record = store.task_status("task-rea-001")

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["recovery_ai_verification_recorded"] is True
    assert row["status"] == "BLOCKED"
    assert row["exit_code"] == 1
    assert row["independent_verification"]["candidate_sha"] == SHA_HEAD
    assert row["recovery_ai"]["independent_verification"]["verification_run_id"] == 123
    assert recovery_record["held"] is True
    assert recovery_record["independent_verification"]["status"] == "VERIFIED_PENDING_REVIEW"
    assert recovery_record["independent_verification"]["hold_clear_authorized"] is False


def test_persist_pending_review_creates_review_hold_without_counting_task_failure(tmp_path):
    import json

    provisional = tmp_path / "minimal-autonomous-loop.jsonl"
    state_path = tmp_path / "recovery-ai-state.json"
    provisional.write_text(json.dumps(_row()) + "\n", encoding="utf-8")
    store = RecoveryStore(state_path)
    store.ensure_initialized()

    result = persist_pending_review(provisional, _verification(), state_path)
    record = store.task_status("task-rea-001")

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert record["held"] is True
    assert record["hold_reason"] == "independent_verification_pending_review"
    assert record["hold_category"] == "independent_verification"
    assert record["consecutive_failures"] == 0
    assert record["independent_verification"]["status"] == "VERIFIED_PENDING_REVIEW"
    assert record["independent_verification"]["recovery_ai_resume_authorized"] is False
    assert record["independent_verification"]["hold_clear_authorized"] is False
