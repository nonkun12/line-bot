from __future__ import annotations

import pytest

from scripts.control_tower_orchestrator import coordinate_outcome


def verified_success(status="PASS"):
    base = "a" * 40
    produced = "b" * 40 if status == "PASS" else base
    return {
        "task_id": "task-a",
        "status": status,
        "rea": {
            "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": base,
            "critical_count": 0, "blocking_count": 0,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
            "scanner_status": "PASS", "finding_count": 0,
            "findings_truncated": False, "findings": [],
        },
        "exit_code": 0,
        "base_sha": base,
        "produced_sha": produced,
        "run_nonce": "c" * 32,
        "recovery_ai": {
            "recorded": True, "verified": True, "status": status,
            "evidence": {
                "task_id": "task-a", "base_sha": base,
                "produced_sha": produced, "run_nonce": "c" * 32,
            },
        },
        "control_tower": {"recorded": True},
    }


def test_verified_success_requires_all_evidence_and_allows_controlled_continue():
    decision = coordinate_outcome(verified_success())
    assert decision["phase"] == "REPORT"
    assert decision["next_action"] == "REPORT_VERIFIED_SUCCESS"
    assert decision["allow_continue"] is True



def test_verified_no_change_is_reported_without_success_or_continuation():
    decision = coordinate_outcome(verified_success("NO_CHANGE"))
    assert decision["phase"] == "REPORT"
    assert decision["next_action"] == "REPORT_NO_CHANGE"
    assert decision["reason_code"] == "verified_no_change"
    assert decision["allow_continue"] is False


def test_rea_evidence_is_required_and_must_match_base_sha():
    result = verified_success()
    result.pop("rea")
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"

    result = verified_success()
    result["rea"]["target_sha"] = "f" * 40
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"


def test_rea_cannot_grant_execution_or_hold_clear_authority():
    result = verified_success()
    result["rea"]["execution_authorized"] = True
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"

def test_rea_high_or_critical_blocking_count_is_rejected():
    result = verified_success()
    result["rea"]["blocking_count"] = 1
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"


def test_task_identity_rejects_path_separators_whitespace_and_non_ascii():
    for task_id in ("../task-a", "task a", "タスク-a", "ｔａｓｋ-a"):
        result = verified_success()
        result["task_id"] = task_id
        decision = coordinate_outcome(result)
        assert decision["allow_continue"] is False
        assert decision["reason_code"] == "invalid_task_identity"


def test_recovery_success_must_match_exact_run_evidence():
    result = verified_success()
    result["recovery_ai"]["evidence"]["run_nonce"] = "d" * 32
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "recovery_run_evidence_mismatch"


def test_no_change_requires_identical_shas():
    result = verified_success("NO_CHANGE")
    result["produced_sha"] = "d" * 40
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "no_change_sha_mismatch"


def test_success_without_recovery_record_fails_closed():
    result = verified_success()
    result.pop("recovery_ai")
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "recovery_evidence_missing"


def test_success_without_recovery_verification_fails_closed():
    result = verified_success()
    result["recovery_ai"] = {"recorded": True, "verified": False, "status": "PASS"}
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "recovery_verification_mismatch"


def test_bool_exit_code_is_not_accepted_as_integer_zero():
    result = verified_success()
    result["exit_code"] = False
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "success_exit_code_invalid"


def test_verified_candidate_pending_review_is_not_misclassified_as_external_prerequisite():
    result = {
        "task_id": "task-a",
        "status": "BLOCKED",
        "failure_reason": "rea_artifact_hold",
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "review_state": "HUMAN_REVIEW_REQUIRED",
        "task_completed": False,
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "independent_verification": {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": "b" * 40,
            "candidate_branch": "rea-candidate/987",
            "verification_run_id": 987,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    decision = coordinate_outcome(result)
    assert decision["phase"] == "HOLD"
    assert decision["next_action"] == "HOLD_FOR_REVIEW"
    assert decision["reason_code"] == "independent_verification_passed_human_review_required"
    assert decision["allow_continue"] is False
    assert decision["repair_executed"] is False


def test_pending_review_with_candidate_sha_mismatch_remains_blocked():
    result = {
        "task_id": "task-a",
        "status": "BLOCKED",
        "failure_reason": "rea_artifact_hold",
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "review_state": "HUMAN_REVIEW_REQUIRED",
        "task_completed": False,
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "independent_verification": {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": "c" * 40,
            "candidate_branch": "rea-candidate/987",
            "verification_run_id": 987,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    decision = coordinate_outcome(result)
    assert decision["phase"] == "BLOCKED"
    assert decision["reason_code"] == "external_prerequisite_missing"
    assert decision["allow_continue"] is False


def test_blocked_is_not_promoted_to_stop_or_sent_to_recovery():
    decision = coordinate_outcome({
        "task_id": "task-a", "status": "BLOCKED", "exit_code": 80,
        "control_tower": {"recorded": True},
        "recovery_ai": {"recorded": True, "decision": {"action": "REPAIR_ONCE"}},
    })
    assert decision["phase"] == "BLOCKED"
    assert decision["next_action"] == "REPORT_BLOCKED"
    assert decision["reason_code"] == "external_prerequisite_missing"
    assert decision["allow_continue"] is False


@pytest.mark.parametrize(
    ("status", "expected_phase", "expected_action"),
    [
        ("NOT_RUN", "BLOCKED", "REPORT_NOT_RUN"),
        ("HOLD", "HOLD", "HOLD_FOR_REVIEW"),
        ("STOP", "STOP", "STOP_AND_REPORT"),
        ("STOPPED", "STOP", "STOP_AND_REPORT"),
    ],
)
def test_terminal_gate_states_keep_distinct_semantics(status, expected_phase, expected_action):
    decision = coordinate_outcome({"task_id": "task-a", "status": status, "exit_code": 81})
    assert decision["phase"] == expected_phase
    assert decision["next_action"] == expected_action
    assert decision["allow_continue"] is False


def test_repair_once_is_a_plan_not_a_claim_of_execution():
    decision = coordinate_outcome({
        "task_id": "task-a", "status": "FAIL", "exit_code": 1,
        "base_sha": "a" * 40,
        "rea": {"gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": "a" * 40,
                "critical_count": 0, "blocking_count": 0,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
                "scanner_status": "PASS", "finding_count": 0,
                "findings_truncated": False, "findings": []},
        "control_tower": {"recorded": True},
        "recovery_ai": {"recorded": True, "decision": {"action": "REPAIR_ONCE"}},
    })
    assert decision["phase"] == "DIAGNOSE"
    assert decision["next_action"] == "PREPARE_BOUNDED_REPAIR_REVIEW"
    assert decision["repair_executed"] is False
    assert decision["allow_continue"] is False


def test_retry_is_a_plan_not_an_execution_or_permission_to_continue():
    decision = coordinate_outcome({
        "task_id": "task-a", "status": "FAIL", "exit_code": 1,
        "base_sha": "a" * 40,
        "rea": {"gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": "a" * 40,
                "critical_count": 0, "blocking_count": 0,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
                "scanner_status": "PASS", "finding_count": 0,
                "findings_truncated": False, "findings": []},
        "control_tower": {"recorded": True},
        "recovery_ai": {"recorded": True, "decision": {"action": "RETRY"}},
    })
    assert decision["phase"] == "RECOVER"
    assert decision["next_action"] == "SCHEDULE_BOUNDED_RETRY"
    assert decision["retry_executed"] is False
    assert decision["allow_continue"] is False


def test_unknown_recovery_action_requires_human_review():
    decision = coordinate_outcome({
        "task_id": "task-a", "status": "FAIL", "exit_code": 1,
        "base_sha": "a" * 40,
        "rea": {"gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": "a" * 40,
                "critical_count": 0, "blocking_count": 0,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
                "scanner_status": "PASS", "finding_count": 0,
                "findings_truncated": False, "findings": []},
        "control_tower": {"recorded": True},
        "recovery_ai": {"recorded": True, "decision": {"action": "RUN_ARBITRARY_COMMAND"}},
    })
    assert decision["phase"] == "STOP"
    assert decision["next_action"] == "STOP_AND_REPORT"


def test_recovery_hold_is_not_classified_as_stop():
    decision = coordinate_outcome({
        "task_id": "task-a", "status": "FAIL", "exit_code": 1,
        "base_sha": "a" * 40,
        "rea": {"gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": "a" * 40,
                "critical_count": 0, "blocking_count": 0,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
                "scanner_status": "PASS", "finding_count": 0,
                "findings_truncated": False, "findings": []},
        "control_tower": {"recorded": True},
        "recovery_ai": {"recorded": True, "decision": {"action": "HOLD"}},
    })
    assert decision["phase"] == "HOLD"
    assert decision["next_action"] == "HOLD_FOR_REVIEW"
    assert decision["allow_continue"] is False


def test_missing_observer_persistence_fails_closed():
    result = verified_success()
    result["control_tower"] = {"recorded": False}
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["phase"] == "STOP"
    assert decision["reason_code"] == "control_tower_observation_missing"

def test_rea_pass_with_incomplete_metadata_is_rejected():
    result = verified_success()
    result["rea"].pop("mode")
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"


def test_rea_pass_with_truncated_or_high_severity_findings_is_rejected():
    result = verified_success()
    result["rea"]["findings"] = [{"severity": "HIGH"}]
    result["rea"]["finding_count"] = 1
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "rea_evidence_missing_or_invalid"



@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("task_id", "task-b"),
        ("base_sha", "f" * 40),
        ("produced_sha", "e" * 40),
    ],
)
def test_recovery_evidence_identity_mismatch_fails_closed(field, value):
    result = verified_success()
    result["recovery_ai"]["evidence"][field] = value
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == "recovery_run_evidence_mismatch"


@pytest.mark.parametrize(
    ("field", "value", "expected_reason"),
    [
        ("base_sha", "short", "rea_evidence_missing_or_invalid"),
        ("base_sha", "A" * 40, "rea_evidence_missing_or_invalid"),
        ("base_sha", None, "rea_evidence_missing_or_invalid"),
        ("produced_sha", "short", "run_identity_invalid"),
        ("produced_sha", "A" * 40, "run_identity_invalid"),
        ("produced_sha", None, "run_identity_invalid"),
    ],
)
def test_invalid_sha_format_fails_closed(field, value, expected_reason):
    result = verified_success()
    result[field] = value
    decision = coordinate_outcome(result)
    assert decision["allow_continue"] is False
    assert decision["reason_code"] == expected_reason
