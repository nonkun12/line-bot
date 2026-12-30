import copy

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
            "repository": {"full_name": "nonkun12/line-bot"},
            "head_sha": "c" * 40,
        },
        "failure_log": f"MINIMAL_LOOP:HALT task={TASK_ID} fingerprint={FINGERPRINT} reason=recovery_ai_requires_hold",
        "pytest_run": {
            "id": 102,
            "run_attempt": 1,
            "path": ".github/workflows/pytest.yml",
            "conclusion": "success",
            "repository": {"full_name": "nonkun12/line-bot"},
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
            "repository": {"full_name": "nonkun12/line-bot"},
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


@pytest.mark.parametrize(
    ("field", "value"),
    [("event", "push"), ("head_branch", "feature/untrusted")],
)
def test_rea_run_must_be_workflow_run_on_default_branch(field, value):
    data = _valid_inputs()
    data["rea_run"][field] = value
    with pytest.raises(ValueError, match="trusted default-branch workflow_run"):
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
