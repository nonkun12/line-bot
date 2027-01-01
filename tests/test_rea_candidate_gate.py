from __future__ import annotations

import hashlib
import json

from core.rea_candidate_gate import validate_candidate_publication

BASE = "a" * 40
HEAD = "b" * 40
TASK = "task-001"
PATHS = ["core/example.py"]


def valid_inputs():
    row = {
        "task_id": TASK, "status": "BLOCKED", "exit_code": 1,
        "failure_reason": "rea_artifact_hold", "base_sha": BASE, "produced_sha": HEAD,
        "rea_artifact": {
            "status": "HOLD", "reason_code": "verification_incomplete",
            "tests": "UNKNOWN", "risk": "MEDIUM", "diff_scan": "PASS",
            "stop_state": "INACTIVE", "hold_state": "CLEAR", "changed_file_count": 1,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "provisional": True,
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "run_nonce": "9" * 32,
        "recovery_ai": {
            "recorded": False, "status": "PROVISIONAL",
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
        "execution_approval": {
            "gate": "PASS", "execution_authorized": True, "scope": "execution",
            "actor": "nonkun12", "task_id": TASK, "base_sha": BASE,
            "instruction_sha256": "c" * 64, "allowed_paths_sha256": "d" * 64,
            "consumption": {
                "gate": "PASS", "reason_code": "approval_consumed_once",
                "marker_ref": "refs/heads/rsi-approval-consumed/" + "e" * 64,
                "marker_sha": BASE,
            },
        },
    }
    task = {"id": TASK, "instruction": "Add a bounded test", "allowed_paths": PATHS}
    allowed_digest = hashlib.sha256(json.dumps(sorted(PATHS), ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    row["instruction_sha256"] = "f" * 64
    row["allowed_paths_sha256"] = allowed_digest
    row["execution_approval"]["allowed_paths_sha256"] = allowed_digest
    row["execution_approval"]["instruction_sha256"] = "f" * 64
    catalog_task = {**task, "execution_approved": True}
    return [row], {"tasks": [task]}, {"tasks": [catalog_task]}


def validate(rows=None, queue=None, catalog=None, paths=PATHS, expected_run_id=None):
    default_rows, default_queue, default_catalog = valid_inputs()
    return validate_candidate_publication(
        default_rows if rows is None else rows,
        default_queue if queue is None else queue,
        default_catalog if catalog is None else catalog,
        expected_base_sha=BASE, observed_head_sha=HEAD, changed_paths=paths,
        expected_run_id=expected_run_id,
    )


def test_single_explicitly_approved_task_can_publish_candidate_only():
    result = validate()
    assert result["allowed"] is True
    assert result["status"] == "PASS"
    assert result["merge_deploy_authorized"] is False


def test_run_local_policy_admission_can_publish_only_exact_run_candidate():
    rows, _, _ = valid_inputs()
    approval = rows[0]["execution_approval"]
    approval["scope"] = "run_local_test_policy"
    approval["actor"] = "policy-admission-run-52732716587"
    approval["reason_code"] = "run_local_test_policy_admission"

    result = validate(rows=rows, expected_run_id=52732716587)

    assert result["allowed"] is True
    assert result["status"] == "PASS"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False
    assert validate(rows=rows, expected_run_id=52732716588)["reason_code"] == "candidate_execution_approval_invalid"
    assert validate(rows=rows)["reason_code"] == "candidate_execution_approval_invalid"


def test_exact_catalog_preapproved_execution_can_publish_candidate_only():
    rows, queue, catalog = valid_inputs()
    approval = rows[0]["execution_approval"]
    approval["scope"] = "catalog_preapproved_execution"
    approval["reason_code"] = "exact_catalog_execution_approval"
    approval["actor"] = "catalog-preapproved"

    result = validate(rows=rows, queue=queue, catalog=catalog)

    assert result["allowed"] is True
    assert result["status"] == "PASS"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False

    approval["actor"] = "untrusted-actor"
    assert validate(rows=rows, queue=queue, catalog=catalog)["reason_code"] == "candidate_execution_approval_invalid"


def test_reviewed_catalog_preapproval_can_publish_candidate_only():
    rows, queue, catalog = valid_inputs()
    approval = rows[0]["execution_approval"]
    approval["scope"] = "catalog_preapproved_execution"
    approval["reason_code"] = "reviewed_catalog_preapproval"
    approval["actor"] = "catalog-preapproved"

    result = validate(rows=rows, queue=queue, catalog=catalog)

    assert result["allowed"] is True
    assert result["status"] == "PASS"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False

    approval["actor"] = "untrusted-actor"
    assert validate(rows=rows, queue=queue, catalog=catalog)["reason_code"] == "candidate_execution_approval_invalid"


def test_missing_or_replayed_approval_blocks_candidate():
    rows, _, _ = valid_inputs()
    rows[0]["execution_approval"]["consumption"]["gate"] = "BLOCKED"
    assert validate(rows=rows)["reason_code"] == "candidate_execution_approval_invalid"


def test_candidate_requires_independent_verification_only_hold():
    rows, _, _ = valid_inputs()
    rows[0]["failure_reason"] = "some_other_failure"
    assert validate(rows=rows)["reason_code"] == "candidate_not_blocked_only_by_independent_verification"


def test_high_risk_or_unknown_risk_never_enters_candidate_queue():
    rows, _, _ = valid_inputs()
    rows[0]["rea_artifact"]["risk"] = "HIGH"
    assert validate(rows=rows)["reason_code"] == "candidate_rea_conditions_not_met"


def test_stop_hold_and_path_allowlist_are_mandatory():
    rows, _, _ = valid_inputs()
    rows[0]["rea_artifact"]["stop_state"] = "ACTIVE"
    assert validate(rows=rows)["reason_code"] == "candidate_rea_conditions_not_met"
    assert validate(paths=["core/other.py"])["reason_code"] == "candidate_changed_paths_outside_allowlist"


def test_catalog_approval_and_exact_sha_are_mandatory():
    rows, queue, catalog = valid_inputs()
    catalog["tasks"][0]["execution_approved"] = False
    assert validate(rows=rows, queue=queue, catalog=catalog)["reason_code"] == "candidate_task_definition_not_approved"
    assert validate_candidate_publication(
        rows, queue, catalog, expected_base_sha=BASE, observed_head_sha=BASE, changed_paths=PATHS
    )["reason_code"] == "candidate_has_no_commit"


def test_candidate_requires_non_persistent_preverification_state():
    rows, _, _ = valid_inputs()
    rows[0]["recovery_ai"]["recorded"] = True
    assert validate(rows=rows)["reason_code"] == "candidate_preverification_state_was_persisted"
    rows, _, _ = valid_inputs()
    rows[0]["control_tower"]["recorded"] = True
    assert validate(rows=rows)["reason_code"] == "candidate_preverification_state_was_persisted"


def test_candidate_rejects_mismatched_instruction_or_path_digests():
    rows, _, _ = valid_inputs()
    rows[0]["instruction_sha256"] = "9" * 64
    assert validate(rows=rows)["reason_code"] == "candidate_execution_approval_invalid"
    rows, _, _ = valid_inputs()
    rows[0]["execution_approval"]["allowed_paths_sha256"] = "8" * 64
    assert validate(rows=rows)["reason_code"] == "candidate_execution_approval_invalid"


def test_multiple_task_rows_are_not_combined_into_one_candidate():
    rows, queue, catalog = valid_inputs()
    assert validate(rows=rows * 2, queue=queue, catalog=catalog)["reason_code"] == "candidate_requires_exactly_one_task"


def test_approval_summary_is_sanitized():
    from scripts.run_minimal_autonomous_loop import _sanitized_execution_approval

    value = {
        "gate": "PASS", "reason_code": "authenticated_workflow_dispatch_approval",
        "execution_authorized": True, "scope": "execution", "actor": "nonkun12",
        "task_id": TASK, "instruction_sha256": "c" * 64,
        "allowed_paths_sha256": "d" * 64, "base_sha": BASE,
        "secret": "must-not-copy",
        "consumption": {
            "gate": "PASS", "reason_code": "approval_consumed_once",
            "marker_ref": "refs/heads/rsi-approval-consumed/" + "e" * 64,
            "marker_sha": BASE, "token": "must-not-copy",
        },
    }
    result = _sanitized_execution_approval(value)
    assert result is not None
    assert "secret" not in result
    assert "token" not in result["consumption"]
    assert result["consumption"]["marker_sha"] == BASE


def test_provisional_candidate_does_not_require_early_recovery_or_control_tower_writes():
    rows, queue, catalog = valid_inputs()
    row = rows[0]
    row["finalization_state"] = "PROVISIONAL"
    row["task_completed"] = False
    row["recovery_ai"] = {
        "recorded": False,
        "status": "PROVISIONAL",
        "reason": "awaiting_exact_independent_verification",
    }
    row["control_tower"] = {
        "recorded": False,
        "orchestration": {
            "phase": "PROVISIONAL",
            "allow_continue": False,
            "repair_executed": False,
        },
    }

    result = validate_candidate_publication(
        rows=rows,
        queue_data=queue,
        catalog_data=catalog,
        expected_base_sha=BASE,
        observed_head_sha=HEAD,
        changed_paths=["core/example.py"],
    )

    assert result["allowed"] is True
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_provisional_candidate_rejects_any_early_recovery_or_control_tower_write():
    rows, queue, catalog = valid_inputs()
    row = rows[0]
    row["finalization_state"] = "PROVISIONAL"
    row["task_completed"] = False
    row["recovery_ai"] = {"recorded": True, "status": "PASS"}
    row["control_tower"] = {"recorded": False, "orchestration": {
        "phase": "PROVISIONAL", "allow_continue": False, "repair_executed": False,
    }}

    result = validate_candidate_publication(
        rows=rows,
        queue_data=queue,
        catalog_data=catalog,
        expected_base_sha=BASE,
        observed_head_sha=HEAD,
        changed_paths=["core/example.py"],
    )

    assert result["allowed"] is False
    assert result["reason_code"] == "candidate_preverification_state_was_persisted"


def test_provisional_candidate_does_not_require_early_recovery_or_control_tower_writes():
    rows, queue, catalog = valid_inputs()
    row = rows[0]
    row["finalization_state"] = "PROVISIONAL"
    row["task_completed"] = False
    row["recovery_ai"] = {
        "recorded": False,
        "status": "PROVISIONAL",
        "reason": "awaiting_exact_independent_verification",
    }
    row["control_tower"] = {
        "recorded": False,
        "orchestration": {
            "phase": "PROVISIONAL",
            "allow_continue": False,
            "repair_executed": False,
        },
    }

    result = validate_candidate_publication(
        rows=rows,
        queue_data=queue,
        catalog_data=catalog,
        expected_base_sha=BASE,
        observed_head_sha=HEAD,
        changed_paths=["core/example.py"],
    )

    assert result["allowed"] is True
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_provisional_candidate_rejects_any_early_recovery_or_control_tower_write():
    rows, queue, catalog = valid_inputs()
    row = rows[0]
    row["finalization_state"] = "PROVISIONAL"
    row["task_completed"] = False
    row["recovery_ai"] = {"recorded": True, "status": "PASS"}
    row["control_tower"] = {"recorded": False, "orchestration": {
        "phase": "PROVISIONAL", "allow_continue": False, "repair_executed": False,
    }}

    result = validate_candidate_publication(
        rows=rows,
        queue_data=queue,
        catalog_data=catalog,
        expected_base_sha=BASE,
        observed_head_sha=HEAD,
        changed_paths=["core/example.py"],
    )

    assert result["allowed"] is False
    assert result["reason_code"] == "candidate_preverification_state_was_persisted"
