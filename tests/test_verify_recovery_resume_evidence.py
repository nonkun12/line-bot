import copy
import hashlib
import json

import pytest

from scripts.verify_recovery_resume_evidence import validate_resume_evidence


TASK_ID = "task-refill-cli-test-20261102"
REPAIR_SHA = "a" * 40
FINGERPRINT = "b" * 64


def _valid_inputs():
    return {
        "task_id": TASK_ID,
        "repair_sha": REPAIR_SHA,
        "failure_run_id": 101,
        "pytest_run_id": 102,
        "rea_run_id": 103,
        "confirm_cause_fixed": True,
        "durable_state": {
            "recovery_ai": {
                "tasks": {
                    TASK_ID: {
                        "held": False,
                        "resume_requires_review": True,
                        "last_fingerprint": FINGERPRINT,
                    }
                }
            }
        },
        "failure_run": {
            "id": 101,
            "run_attempt": 1,
            "path": ".github/workflows/distributed-autonomous-loop.yml",
            "conclusion": "failure",
            "repository": {"id": 1287811740, "name": "line-bot"},
            "head_sha": "c" * 40,
        },
        "failure_log": f"MINIMAL_LOOP:HALT task={TASK_ID} fingerprint={FINGERPRINT} reason=recovery_ai_requires_hold",
        "pytest_run": {
            "id": 102,
            "run_attempt": 1,
            "path": ".github/workflows/pytest.yml",
            "conclusion": "success",
            "repository": {"id": 1287811740, "name": "line-bot"},
            "head_sha": REPAIR_SHA,
        },
        "pytest_receipt": {
            "schema_version": 1,
            "receipt_type": "pytest_verification",
            "run_id": 102,
            "run_attempt": 1,
            "repository": "nonkun12/line-bot",
            "workflow": "Pytest",
            "workflow_ref": "nonkun12/line-bot/.github/workflows/pytest.yml@refs/heads/repair",
            "verified_sha": REPAIR_SHA,
            "test_outcome": "SUCCESS",
            "job_outcome": "SUCCESS",
            "test_success": True,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        },
        "rea_run": {
            "id": 103,
            "run_attempt": 1,
            "path": ".github/workflows/rea-independent-verification.yml",
            "conclusion": "success",
            "repository": {"id": 1287811740, "name": "line-bot"},
            "head_sha": "c" * 40,
            "event": "workflow_run",
            "head_branch": "main",
        },
        "rea_receipt": {
            "schema_version": 2,
            "run_id": 103,
            "run_attempt": 1,
            "base_sha": "c" * 40,
            "verified_sha": REPAIR_SHA,
            "test_outcome": "SUCCESS",
            "identity_outcome": "SUCCESS",
            "risk": "LOW",
            "rea_finding_count": 0,
            "rea_diff_sha256": "d" * 64,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    }


def test_rea_workflow_run_accepts_default_branch_sha_when_receipt_binds_candidate():
    data = _valid_inputs()
    data["rea_run"]["head_sha"] = "e" * 40
    result = validate_resume_evidence(**data)
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["repair_sha"] == REPAIR_SHA


def test_rea_pull_request_accepts_exact_same_repository_main_head():
    data = _valid_inputs()
    data["rea_run"].update({
        "event": "pull_request",
        "head_sha": REPAIR_SHA,
        "pull_requests": [{
            "head": {"sha": REPAIR_SHA, "repo": {"id": 1287811740, "name": "line-bot"}},
            "base": {"ref": "main", "repo": {"id": 1287811740, "name": "line-bot"}},
        }],
    })
    result = validate_resume_evidence(**data)
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"


@pytest.mark.parametrize("mutation", [
    lambda pr: pr["head"].update(sha="e" * 40),
    lambda pr: pr["head"].update(repo={"id": 999999, "name": "line-bot"}),
    lambda pr: pr["base"].update(ref="untrusted"),
    lambda pr: pr["base"].update(repo={"id": 999999, "name": "line-bot"}),
])
def test_rea_pull_request_rejects_untrusted_pr_identity(mutation):
    data = _valid_inputs()
    data["rea_run"].update({
        "event": "pull_request",
        "head_sha": REPAIR_SHA,
        "pull_requests": [{
            "head": {"sha": REPAIR_SHA, "repo": {"id": 1287811740, "name": "line-bot"}},
            "base": {"ref": "main", "repo": {"id": 1287811740, "name": "line-bot"}},
        }],
    })
    mutation(data["rea_run"]["pull_requests"][0])
    with pytest.raises(ValueError, match="REA pull_request"):
        validate_resume_evidence(**data)


@pytest.mark.parametrize(
    ("field", "value"),
    [("event", "push"), ("head_branch", "feature/untrusted")],
)
def test_rea_run_must_be_workflow_run_on_default_branch(field, value):
    data = _valid_inputs()
    data["rea_run"][field] = value
    with pytest.raises(ValueError, match="trusted"):
        validate_resume_evidence(**data)


def test_exact_task_failure_and_matching_test_rea_receipts_are_accepted():
    data = _valid_inputs()
    before = copy.deepcopy(data["durable_state"])
    result = validate_resume_evidence(**data)
    assert data["durable_state"] == before
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["failure_fingerprint"] == FINGERPRINT
    assert result["hold_clear_authorized"] is False
    assert result["recovery_ai_resume_authorized"] is False


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("pytest_run", "head_sha"), "e" * 40, "commit SHA mismatch"),
        (("pytest_run", "conclusion"), "failure", "conclusion"),
        (("pytest_receipt", "run_id"), 999, "pytest receipt"),
        (("pytest_receipt", "verified_sha"), "e" * 40, "pytest receipt"),
        (("pytest_receipt", "test_success"), False, "pytest receipt"),
        (("rea_receipt", "risk"), "UNKNOWN", "REA receipt"),
        (("rea_receipt", "risk"), "HIGH", "REA receipt"),
        (("rea_receipt", "test_outcome"), "FAILURE", "REA receipt"),
        (("rea_receipt", "rea_finding_count"), -1, "REA receipt"),
        (("rea_receipt", "execution_authorized"), True, "forbidden authority"),
    ],
)
def test_mismatched_or_unsafe_evidence_is_rejected(path, value, message):
    data = _valid_inputs()
    data[path[0]][path[1]] = value
    with pytest.raises(ValueError, match=message):
        validate_resume_evidence(**data)


def test_wrong_task_failure_log_is_rejected():
    data = _valid_inputs()
    data["failure_log"] = "MINIMAL_LOOP:HALT task=some-other-task"
    with pytest.raises(ValueError, match="exact task halted"):
        validate_resume_evidence(**data)


def test_missing_human_confirmation_is_rejected():
    data = _valid_inputs()
    data["confirm_cause_fixed"] = False
    with pytest.raises(ValueError, match="human confirmation"):
        validate_resume_evidence(**data)


def test_task_must_be_pending_or_previously_reviewed_without_evidence_binding():
    data = _valid_inputs()
    record = data["durable_state"]["recovery_ai"]["tasks"][TASK_ID]
    record["resume_requires_review"] = False
    with pytest.raises(ValueError, match="not awaiting or eligible"):
        validate_resume_evidence(**data)

    record["resume_reviewed_at"] = "2026-12-09T11:27:53.289242+00:00"
    result = validate_resume_evidence(**data)
    assert result["repair_sha"] == REPAIR_SHA

    record["resume_reviewed_evidence_status"] = "VERIFIED"
    with pytest.raises(ValueError, match="not awaiting or eligible"):
        validate_resume_evidence(**data)


def test_evidence_run_ids_must_be_distinct():
    data = _valid_inputs()
    data["rea_run_id"] = data["pytest_run_id"]
    with pytest.raises(ValueError, match="distinct"):
        validate_resume_evidence(**data)


def test_missing_fingerprint_fails_closed():
    data = _valid_inputs()
    data["durable_state"]["recovery_ai"]["tasks"][TASK_ID]["last_fingerprint"] = ""
    with pytest.raises(ValueError, match="fingerprint"):
        validate_resume_evidence(**data)



@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("failure_run", "id"), 999, "run ID mismatch"),
        (("failure_run", "path"), ".github/workflows/other.yml", "workflow path"),
        (("failure_run", "repository"), {"full_name": "attacker/fork"}, "repository mismatch"),
        (("pytest_run", "repository"), {"full_name": "attacker/fork"}, "repository mismatch"),
        (("rea_run", "path"), ".github/workflows/other.yml", "workflow path"),
    ],
)
def test_run_metadata_mismatch_is_rejected(path, value, message):
    data = _valid_inputs()
    data[path[0]][path[1]] = value
    with pytest.raises(ValueError, match=message):
        validate_resume_evidence(**data)


def test_invalid_repair_sha_is_rejected():
    data = _valid_inputs()
    data["repair_sha"] = "not-a-sha"
    with pytest.raises(ValueError, match="repair SHA"):
        validate_resume_evidence(**data)


def test_test_and_rea_must_verify_the_same_repair_sha():
    data = _valid_inputs()
    data["rea_receipt"]["verified_sha"] = "e" * 40
    with pytest.raises(ValueError, match="REA receipt"):
        validate_resume_evidence(**data)



def test_failure_log_must_bind_the_exact_durable_fingerprint():
    data = _valid_inputs()
    data["failure_log"] = f"MINIMAL_LOOP:HALT task={TASK_ID} fingerprint={'c' * 64}"
    with pytest.raises(ValueError, match="durable failure fingerprint"):
        validate_resume_evidence(**data)

@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("pytest_run", "run_attempt"), 2, "pytest receipt"),
        (("pytest_receipt", "run_attempt"), 2, "pytest receipt"),
        (("rea_run", "run_attempt"), 2, "REA receipt"),
        (("rea_receipt", "run_attempt"), 2, "REA receipt"),
        (("rea_receipt", "schema_version"), 1, "REA receipt"),
    ],
)
def test_workflow_attempt_and_receipt_schema_are_bound(path, value, message):
    data = _valid_inputs()
    data[path[0]][path[1]] = value
    with pytest.raises(ValueError, match=message):
        validate_resume_evidence(**data)


def _failure_artifact_record():
    return {
        "task_id": TASK_ID,
        "status": "FAIL",
        "exit_code": 84,
        "child_exit_code": 84,
        "base_sha": "c" * 40,
        "produced_sha": "c" * 40,
        "recovery_ai": {
            "recorded": True,
            "status": "FAIL",
            "decision": {
                "action": "HOLD",
                "task_id": TASK_ID,
                "requires_human": True,
                "fingerprint": FINGERPRINT,
            },
        },
    }


def test_exact_failure_artifact_binds_task_and_fingerprint_when_log_is_generic():
    data = _valid_inputs()
    record = data["durable_state"]["recovery_ai"]["tasks"][TASK_ID]
    record["failure_provenance"] = {
        "source_run_id": 101,
        "source_run_attempt": 1,
        "result_status": "FAIL",
        "exit_code": 84,
        "base_sha": "c" * 40,
        "produced_sha": "c" * 40,
    }
    data["failure_log"] = "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"
    data["failure_results"] = [_failure_artifact_record()]
    result = validate_resume_evidence(**data)
    assert result["failure_fingerprint"] == FINGERPRINT


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda item: item.update(task_id="another-task"), "exactly one result"),
        (lambda item: item["recovery_ai"]["decision"].update(fingerprint="c" * 64), "does not bind task"),
        (lambda item: item.update(exit_code=1), "does not bind task"),
    ],
)
def test_failure_artifact_must_bind_exact_task_and_durable_provenance(change, message):
    data = _valid_inputs()
    record = data["durable_state"]["recovery_ai"]["tasks"][TASK_ID]
    record["failure_provenance"] = {
        "source_run_id": 101,
        "source_run_attempt": 1,
        "result_status": "FAIL",
        "exit_code": 84,
        "base_sha": "c" * 40,
        "produced_sha": "c" * 40,
    }
    data["failure_log"] = "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"
    artifact_record = _failure_artifact_record()
    change(artifact_record)
    data["failure_results"] = [artifact_record]
    with pytest.raises(ValueError, match=message):
        validate_resume_evidence(**data)

def _provisional_obsidian_failure_record():
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    base_sha = "c" * 40
    produced_sha = "d" * 40
    instruction_digest = "1" * 64
    paths_digest = "2" * 64
    fingerprint = FINGERPRINT
    return {
        "task_id": task_id,
        "status": "BLOCKED",
        "exit_code": 1,
        "child_exit_code": 84,
        "failure_reason": "rea_artifact_hold",
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
        "run_nonce": "3" * 32,
        "provisional": True,
        "finalization_state": "FINALIZED_BLOCKED",
        "finalization_failure_reason": "independent_verification_or_finalization_guard_blocked",
        "task_completed": False,
        "execution_approval": {
            "gate": "PASS",
            "scope": "run_local_test_policy",
            "actor": "policy-admission-run-101",
            "reason_code": "run_local_test_policy_admission",
            "task_id": task_id,
            "base_sha": base_sha,
            "instruction_sha256": instruction_digest,
            "allowed_paths_sha256": paths_digest,
            "execution_authorized": True,
            "consumption": {
                "gate": "PASS",
                "reason_code": "approval_consumed_once",
                "marker_ref": "refs/heads/rsi-approval-consumed/" + "9" * 64,
                "marker_sha": base_sha,
            },
        },
        "goal_worker": {
            "base_sha": base_sha,
            "target_sha": produced_sha,
            "changed_paths": ["tests/test_obsidian.py"],
            "patch_sha256": "4" * 64,
            "isolation": "PASS",
            "stop_supervisor": "PASS",
            "rea_gate": "PASS",
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        },
        "post_generation_rea": {
            "status": "PASS",
            "base_sha": base_sha,
            "target_sha": produced_sha,
            "diagnostic_only": False,
            "publish_gate_passed": False,
            "diff_sha256": "5" * 64,
        },
        "rea_artifact": {
            "status": "HOLD",
            "reason_code": "verification_incomplete",
            "tests": "UNKNOWN",
            "risk": "MEDIUM",
            "diff_scan": "PASS",
            "stop_state": "INACTIVE",
            "hold_state": "CLEAR",
            "changed_file_count": 1,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
            "independent_verification": {
                "reason_code": "trusted_run_metadata_missing",
                "verification_run_id": None,
                "verified_sha": None,
            },
        },
        "recovery_ai": {
            "recorded": True,
            "status": "BLOCKED",
            "decision": {
                "action": "HOLD",
                "reason": "non_repairable_failure",
                "task_id": task_id,
                "requires_human": True,
                "fingerprint": fingerprint,
            },
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": "BLOCKED",
                "next_action": "REPORT_BLOCKED",
                "reason_code": "external_prerequisite_missing",
                "allow_continue": False,
                "repair_executed": False,
            },
        },
    }


def test_exact_verified_candidate_pending_human_review_can_be_reviewed_after_repair():
    data = _valid_inputs()
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row["finalization_state"] = "FINALIZED_PENDING_REVIEW"
    row["finalization_failure_reason"] = None
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": "rea-candidate/101",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: admitted_source_function_import_missing_or_ambiguous"
    )
    data["failure_results"] = [row]

    result = validate_resume_evidence(**data)
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_exact_candidate_with_failed_independent_verifier_can_be_reviewed_after_repair():
    data = _valid_inputs()
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row["finalization_failure_reason"] = "verifier_run_failed"
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=BLOCKED\\n"
        "REA_VERIFICATION_REASON=verifier_run_failed\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_produced_sha_is_not_checked_out_head"
    )
    data["failure_results"] = [row]

    result = validate_resume_evidence(**data)

    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_exact_http_error_provisional_rea_hold_can_be_reviewed_after_repair():
    data = _valid_inputs()
    task_id = "review-coverage-gap-f421571328"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row.update({
        "task_id": task_id,
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "finalization_failure_reason": None,
    })
    row["execution_approval"].update({
        "actor": "policy-admission-run-101",
        "task_id": task_id,
    })
    row["goal_worker"].update(changed_paths=["tests/test_universal_app_builder.py"])
    row["recovery_ai"]["decision"].update(task_id=task_id)
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": "rea-candidate/101",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    row["control_tower"]["orchestration"].update(task_id=task_id)
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\n"
        "Global HOLD state could not be re-read after independent verification\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )
    data["failure_results"] = [row]

    result = validate_resume_evidence(**data)

    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    "mutate",
    [
        lambda row: row["goal_worker"].update(changed_paths=["scripts/universal_app_builder.py"]),
        lambda row: row["recovery_ai"]["independent_verification"].update(candidate_sha="0" * 40),
        lambda row: row["control_tower"]["orchestration"].update(allow_continue=True),
        lambda row: row["rea_artifact"].update(hold_clear_authorized=True),
    ],
)
def test_http_error_provisional_rea_resume_evidence_fails_closed_on_mismatch(mutate):
    data = _valid_inputs()
    task_id = "review-coverage-gap-f421571328"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row.update({
        "task_id": task_id,
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "finalization_failure_reason": None,
    })
    row["execution_approval"].update({"actor": "policy-admission-run-101", "task_id": task_id})
    row["goal_worker"].update(changed_paths=["tests/test_universal_app_builder.py"])
    row["recovery_ai"]["decision"].update(task_id=task_id)
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": "rea-candidate/101",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    row["control_tower"]["orchestration"].update(task_id=task_id)
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\n"
        "Global HOLD state could not be re-read after independent verification\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )
    mutate(row)
    data["failure_results"] = [row]

    with pytest.raises(ValueError, match="failure artifact does not bind task"):
        validate_resume_evidence(**data)



def test_exact_provisional_rea_hold_artifact_can_be_reviewed_after_repair():
    data = _valid_inputs()
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {
            "held": False,
            "resume_requires_review": True,
            "last_fingerprint": FINGERPRINT,
        }
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    data["failure_log"] = (
        "REA_CANDIDATE=NOT_ELIGIBLE reason=candidate_execution_approval_invalid\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_did_not_complete_successfully"
    )
    data["failure_results"] = [_provisional_obsidian_failure_record()]

    result = validate_resume_evidence(**data)

    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["failure_fingerprint"] == FINGERPRINT
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    "mutate",
    [
        lambda row: row["goal_worker"].update(changed_paths=["core/obsidian.py"]),
        lambda row: row["post_generation_rea"].update(status="BLOCKED"),
        lambda row: row["rea_artifact"]["independent_verification"].update(verified_sha="0" * 40),
        lambda row: row["control_tower"]["orchestration"].update(allow_continue=True),
    ],
)
def test_provisional_rea_hold_resume_evidence_fails_closed_on_mismatch(mutate):
    data = _valid_inputs()
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["head_sha"] = "c" * 40
    data["failure_log"] = (
        "REA_CANDIDATE=NOT_ELIGIBLE reason=candidate_execution_approval_invalid\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_did_not_complete_successfully"
    )
    row = _provisional_obsidian_failure_record()
    mutate(row)
    data["failure_results"] = [row]
    with pytest.raises(ValueError, match="failure artifact does not bind task"):
        validate_resume_evidence(**data)



def test_exact_verified_candidate_pending_review_after_global_hold_read_failure_is_reviewable():
    data = _valid_inputs()
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row["finalization_state"] = "FINALIZED_PENDING_REVIEW"
    row["finalization_failure_reason"] = None
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": "rea-candidate/101",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "Global HOLD state could not be re-read after independent verification\\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )
    data["failure_results"] = [row]
    result = validate_resume_evidence(**data)
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False



def _http_error_pending_review_inputs_without_global_hold_error():
    data = _valid_inputs()
    task_id = "review-coverage-gap-f421571328"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {"held": False, "resume_requires_review": True, "last_fingerprint": FINGERPRINT}
    }
    data["failure_run"]["id"] = 101
    data["failure_run"]["head_sha"] = "c" * 40
    row = _provisional_obsidian_failure_record()
    row.update({
        "task_id": task_id,
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "finalization_failure_reason": None,
    })
    row["execution_approval"].update({
        "actor": "policy-admission-run-101",
        "task_id": task_id,
    })
    row["goal_worker"].update(changed_paths=["tests/test_universal_app_builder.py"])
    row["recovery_ai"]["decision"].update(task_id=task_id)
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": "rea-candidate/101",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    row["control_tower"]["orchestration"].update(task_id=task_id)
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/101 sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )
    data["failure_results"] = [row]
    return data


def test_exact_http_error_pending_review_without_global_hold_read_error_is_reviewable():
    data = _http_error_pending_review_inputs_without_global_hold_error()

    result = validate_resume_evidence(**data)

    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == "review-coverage-gap-f421571328"
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_http_error_pending_review_without_human_review_finalization_marker_is_rejected():
    data = _http_error_pending_review_inputs_without_global_hold_error()
    data["failure_log"] = data["failure_log"].replace(
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required",
        "REA_TASK_FINALIZATION_REASON=unexpected",
    )

    with pytest.raises(ValueError, match="failure artifact does not bind task"):
        validate_resume_evidence(**data)


def test_catalog_preapproval_from_original_failure_catalog_is_verified_without_granting_authority():
    data = _http_error_pending_review_inputs_without_global_hold_error()
    task_id = "review-coverage-gap-f421571328"
    row = data["failure_results"][0]
    instruction = "tests/test_universal_app_builder.py のみに新しい固有名の回帰テストを1件追加してください。scripts/universal_app_builder.py の github_api が urllib.error.HTTPError を受けたとき、HTTP status code と応答本文（最大1000文字）を含む RuntimeError に変換し、元のHTTPErrorを __cause__ として保持することをモックで検証してください。ネットワーク通信、シークレット参照、OS操作は禁止。実装ファイルや既存テストを変更せず、指定テストファイルへの追記1件だけにしてください。マージ・デプロイは禁止。"
    allowed_paths = ["tests/test_universal_app_builder.py"]
    original_base_sha = "8f722ac8bd5f6fcf21ea57d1db46098628a166b1"
    data["failure_run"]["head_sha"] = original_base_sha
    row["base_sha"] = original_base_sha
    row["goal_worker"]["base_sha"] = original_base_sha
    row["post_generation_rea"]["base_sha"] = original_base_sha
    instruction_hash = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    paths_hash = hashlib.sha256(json.dumps(allowed_paths, separators=(",", ":")).encode("utf-8")).hexdigest()
    row["instruction_sha256"] = instruction_hash
    row["allowed_paths_sha256"] = paths_hash
    row["execution_approval"] = {
        "actor": "catalog-preapproved",
        "scope": "catalog_preapproved_execution",
        "reason_code": "reviewed_catalog_preapproval",
        "gate": "PASS",
        "task_id": task_id,
        "base_sha": original_base_sha,
        "instruction_sha256": instruction_hash,
        "allowed_paths_sha256": paths_hash,
        "execution_authorized": True,
        "consumption": {
            "gate": "PASS",
            "reason_code": "approval_consumed_once",
            "marker_ref": "refs/heads/rsi-approval-consumed/1ba8394460669326c778699ec2b1a164ff7f44af3dd1d12f22da3d27b04b7b07",
            "marker_sha": original_base_sha,
        },
    }
    data["failure_catalog"] = {"tasks": [{
        "id": task_id, "execution_approved": True,
        "instruction": instruction, "allowed_paths": allowed_paths,
    }]}

    result = validate_resume_evidence(**data)

    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["recovery_ai_resume_authorized"] is False


def test_catalog_preapproval_rejects_unapproved_catalog_entry_or_digest_mismatch():
    data = _http_error_pending_review_inputs_without_global_hold_error()
    task_id = "review-coverage-gap-f421571328"
    row = data["failure_results"][0]
    instruction = "Add one isolated regression test to the approved test file only."
    allowed_paths = ["tests/test_universal_app_builder.py"]
    instruction_hash = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    paths_hash = hashlib.sha256(json.dumps(allowed_paths, separators=(",", ":")).encode("utf-8")).hexdigest()
    row["instruction_sha256"] = instruction_hash
    row["allowed_paths_sha256"] = paths_hash
    row["execution_approval"] = {
        "actor": "catalog-preapproved", "scope": "catalog_preapproved_execution",
        "reason_code": "reviewed_catalog_preapproval", "gate": "PASS",
        "task_id": task_id, "base_sha": data["failure_run"]["head_sha"],
        "instruction_sha256": instruction_hash, "allowed_paths_sha256": paths_hash,
        "execution_authorized": True,
        "consumption": {
            "gate": "PASS", "reason_code": "approval_consumed_once",
            "marker_ref": "refs/heads/rsi-approval-consumed/" + "a" * 64,
            "marker_sha": data["failure_run"]["head_sha"],
        },
    }
    data["failure_catalog"] = {"tasks": [{
        "id": task_id, "execution_approved": False,
        "instruction": instruction, "allowed_paths": allowed_paths,
    }]}

    with pytest.raises(ValueError, match="failure artifact does not bind task"):
        validate_resume_evidence(**data)


def test_exact_anchor_owner_review_evidence_is_verified_without_clearing_hold():
    data = _valid_inputs()
    task_id = "review-coverage-gap-d899162953"
    data["task_id"] = task_id
    data["durable_state"]["recovery_ai"]["tasks"] = {
        task_id: {
            "held": True,
            "resume_requires_review": False,
            "owner_review_state": "OWNER_REVIEWED",
            "owner_reviewed_repair_sha": REPAIR_SHA,
            "last_fingerprint": FINGERPRINT,
        }
    }
    data["failure_log"] = (
        f"MINIMAL_LOOP:HALT task={task_id} fingerprint={FINGERPRINT} "
        "reason=recovery_ai_requires_hold"
    )
    result = validate_resume_evidence(**data)
    assert result["status"] == "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW"
    assert result["task_id"] == task_id
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["recovery_ai_resume_authorized"] is False
