import copy
import hashlib
import json

import pytest

from scripts.verify_runtime_task_resume_identity import verify_runtime_task_identity


TASK_ID = "review-coverage-gap-14d64a3a45"
BASE_SHA = "a" * 40
FINGERPRINT = "b" * 64
PATHS = ["tests/test_line_development_worker_v2.py"]
INSTRUCTION = (
    "自律ポリシー test-only-append-v1 による限定テストタスクです。"
    "tests/test_line_development_worker_v2.py の末尾に、"
    "has_python_compile_failure の境界条件を検証する新しいpytest test関数を1つだけ追記してください。"
)


def _valid():
    task = {"id": TASK_ID, "instruction": INSTRUCTION, "allowed_paths": PATHS}
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    catalog_bytes = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode()
    catalog_digest = hashlib.sha256(catalog_bytes).hexdigest()
    instruction_digest = hashlib.sha256(INSTRUCTION.encode()).hexdigest()
    paths_digest = hashlib.sha256(
        json.dumps(PATHS, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    admission = {
        "version": 1, "status": "POLICY_ADMITTED",
        "policy_version": "test-only-append-v1",
        "execution_scope": "one_test_file_append_only",
        "admitted_task_id": TASK_ID, "base_sha": BASE_SHA,
        "admitted_catalog_sha256": catalog_digest,
        "admitted_allowed_path": PATHS[0],
        "persistent_catalog_modified": False,
        "durable_state_modified": False, "held_tasks_resumed": False,
    }
    result = {
        "task_id": TASK_ID, "status": "FAIL", "failure_code": "invalid_task",
        "base_sha": BASE_SHA, "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
        "execution_approval": {
            "gate": "PASS", "scope": "run_local_test_policy",
            "actor": "policy-admission", "task_id": TASK_ID,
            "instruction_sha256": instruction_digest,
            "allowed_paths_sha256": paths_digest, "base_sha": BASE_SHA,
            "execution_authorized": True,
        },
        "recovery_ai": {"decision": {
            "action": "HOLD", "reason": "non_repairable_failure",
            "task_id": TASK_ID, "fingerprint": FINGERPRINT,
        }},
    }
    return {
        "task_id": TASK_ID, "failure_run_id": 77,
        "runtime_queue": {"version": 1, "max_tasks_per_run": 1, "tasks": [task]},
        "runtime_catalog": catalog, "runtime_catalog_bytes": catalog_bytes,
        "admission": admission, "result_rows": [result],
        "failure_run": {
            "id": 77, "run_attempt": 1,
            "path": ".github/workflows/distributed-autonomous-loop.yml",
            "conclusion": "failure", "head_sha": BASE_SHA,
            "repository": {"full_name": "nonkun12/line-bot"},
        },
        "failure_log": f"MINIMAL_LOOP:HALT task={TASK_ID}",
        "durable_state": {"recovery_ai": {"tasks": {TASK_ID: {
            "held": True, "last_category": "invalid_task",
            "last_decision_action": "HOLD",
            "last_decision_reason": "non_repairable_failure",
            "last_fingerprint": FINGERPRINT,
        }}}},
    }


def test_exact_policy_runtime_task_identity_is_verified_without_authority():
    result = verify_runtime_task_identity(**_valid())
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.update(failure_run_id=78), "failed workflow run identity"),
        (lambda d: d["failure_run"].update(run_attempt=0), "failed workflow run identity or attempt"),
        (lambda d: d["failure_run"].pop("run_attempt"), "failed workflow run identity or attempt"),
        (lambda d: d["runtime_queue"]["tasks"][0].update(
            allowed_paths=["tests/test_line_development_worker_v2.py", "core/unsafe.py"]
        ), "differs from its admitted catalog"),
        (lambda d: d["admission"].update(policy_version="other"), "policy admission receipt"),
        (lambda d: d["admission"].update(admitted_catalog_sha256="0" * 64), "policy admission receipt"),
        (lambda d: d["result_rows"][0].update(instruction_sha256="0" * 64), "failed task result"),
        (lambda d: d["result_rows"][0]["recovery_ai"]["decision"].update(fingerprint="0" * 64), "durable Recovery AI HOLD"),
        (lambda d: d["durable_state"]["recovery_ai"]["tasks"][TASK_ID].update(held=False), "durable Recovery AI HOLD"),
        (lambda d: d["failure_run"].update(repository={"full_name": "attacker/repo"}), "failed workflow run identity"),
        (lambda d: d.update(failure_log="MINIMAL_LOOP:HALT task=other"), "failed run log"),
    ],
)
def test_runtime_task_identity_rejects_mismatched_evidence(mutate, message):
    data = _valid()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)


def test_runtime_task_identity_rejects_duplicate_results():
    data = _valid()
    data["result_rows"].append(copy.deepcopy(data["result_rows"][0]))
    with pytest.raises(ValueError, match="exactly one task result"):
        verify_runtime_task_identity(**data)


def test_runtime_task_identity_rejects_duplicate_catalog_id():
    data = _valid()
    data["runtime_catalog"]["tasks"].append(copy.deepcopy(data["runtime_catalog"]["tasks"][0]))
    with pytest.raises(ValueError, match="exactly once"):
        verify_runtime_task_identity(**data)


def test_runtime_task_identity_rejects_catalog_bytes_substitution():
    data = _valid()
    data["runtime_catalog_bytes"] += b" "
    with pytest.raises(ValueError, match="policy admission receipt"):
        verify_runtime_task_identity(**data)


def _valid_obsidian_provisional_rea_hold():
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    base_sha = "a" * 40
    produced_sha = "c" * 40
    instruction = (
        "tests/test_obsidian.py のみに、新しい固有名の pytest 回帰テストを1件だけ追加してください。"
    )
    paths = ["tests/test_obsidian.py"]
    task = {"id": task_id, "instruction": instruction, "allowed_paths": paths}
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    catalog_bytes = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode()
    instruction_digest = hashlib.sha256(instruction.encode()).hexdigest()
    paths_digest = hashlib.sha256(json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    patch_digest = "d" * 64
    diff_digest = "e" * 64
    fingerprint = "f" * 64
    approval = {
        "gate": "PASS", "scope": "run_local_test_policy",
        "actor": "policy-admission-run-77",
        "reason_code": "run_local_test_policy_admission",
        "task_id": task_id, "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest, "base_sha": base_sha,
        "execution_authorized": True,
        "consumption": {
            "gate": "PASS", "reason_code": "approval_consumed_once",
            "marker_ref": "refs/heads/rsi-approval-consumed/" + "9" * 64,
            "marker_sha": base_sha,
        },
    }
    result = {
        "task_id": task_id, "status": "BLOCKED", "exit_code": 1,
        "child_exit_code": 84, "failure_reason": "rea_artifact_hold",
        "base_sha": base_sha, "produced_sha": produced_sha,
        "instruction_sha256": instruction_digest, "allowed_paths_sha256": paths_digest,
        "provisional": True, "finalization_state": "FINALIZED_BLOCKED",
        "finalization_failure_reason": "independent_verification_or_finalization_guard_blocked",
        "task_completed": False, "execution_approval": approval,
        "goal_worker": {
            "base_sha": base_sha, "target_sha": produced_sha,
            "changed_paths": paths, "patch_sha256": patch_digest,
            "isolation": "PASS", "stop_supervisor": "PASS", "rea_gate": "PASS",
            "execution_authorized": False, "patch_authorized": False,
            "merge_deploy_authorized": False,
        },
        "post_generation_rea": {
            "status": "PASS", "base_sha": base_sha, "target_sha": produced_sha,
            "diagnostic_only": False, "publish_gate_passed": False,
            "diff_sha256": diff_digest,
        },
        "rea_artifact": {
            "status": "HOLD", "reason_code": "verification_incomplete",
            "tests": "UNKNOWN", "risk": "MEDIUM", "diff_scan": "PASS",
            "stop_state": "INACTIVE", "hold_state": "CLEAR",
            "changed_file_count": 1, "execution_authorized": False,
            "patch_authorized": False, "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
            "independent_verification": {
                "reason_code": "trusted_run_metadata_missing",
                "verification_run_id": None, "verified_sha": None,
            },
        },
        "rea": {
            "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": base_sha,
            "scanner_status": "PASS", "finding_count": 0,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "recovery_ai": {
            "recorded": True, "status": "BLOCKED",
            "decision": {
                "action": "HOLD", "reason": "non_repairable_failure",
                "task_id": task_id, "fingerprint": fingerprint,
            },
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": "BLOCKED", "next_action": "REPORT_BLOCKED",
                "reason_code": "external_prerequisite_missing",
                "allow_continue": False, "repair_executed": False,
            },
        },
    }
    admission = {
        "version": 1, "policy_version": "test-only-append-v1",
        "status": "POLICY_ADMITTED", "admitted_task_id": task_id,
        "base_sha": base_sha, "admitted_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
        "admitted_allowed_path": paths[0], "persistent_catalog_modified": False,
        "durable_state_modified": False, "held_tasks_resumed": False,
        "admitted_source_path": "core/obsidian.py",
        "admitted_source_function": "ObsidianVault.search_notes",
        "exact_task_dispatch": True, "execution_approved": True, "max_tasks": 1,
        "local_model_provider": "litert-lm", "local_model_name": "gemma4-e2b",
        "local_model_inference_verified": True,
    }
    return {
        "task_id": task_id, "failure_run_id": 77,
        "runtime_queue": {"version": 1, "max_tasks_per_run": 1, "tasks": [task]},
        "runtime_catalog": catalog, "runtime_catalog_bytes": catalog_bytes,
        "admission": admission, "result_rows": [result],
        "failure_run": {
            "id": 77, "run_attempt": 1, "path": ".github/workflows/distributed-autonomous-loop.yml",
            "conclusion": "failure", "head_sha": base_sha,
            "repository": {"full_name": "nonkun12/line-bot"},
        },
        "failure_log": (
            "REA_CANDIDATE=NOT_ELIGIBLE reason=candidate_execution_approval_invalid\n"
            "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_did_not_complete_successfully"
        ),
        "durable_state": {"recovery_ai": {"tasks": {task_id: {
            "held": True, "last_category": "invalid_evidence",
            "last_decision_action": "HOLD", "last_decision_reason": "non_repairable_failure",
            "last_fingerprint": fingerprint,
        }}}},
    }


def test_obsidian_verified_candidate_pending_human_review_identity_is_verified_without_authority():
    data = _valid_obsidian_provisional_rea_hold()
    row = data["result_rows"][0]
    row["finalization_state"] = "FINALIZED_PENDING_REVIEW"
    row["finalization_failure_reason"] = None
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": f"rea-candidate/{data['failure_run_id']}",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: admitted_source_function_import_missing_or_ambiguous"
    )
    result = verify_runtime_task_identity(**data)
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_obsidian_verifier_run_failed_candidate_identity_is_verified_without_resume_authority():
    data = _valid_obsidian_provisional_rea_hold()
    row = data["result_rows"][0]
    row["finalization_failure_reason"] = "verifier_run_failed"
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\n"
        "REA_VERIFICATION_RECONCILIATION=BLOCKED\n"
        "REA_VERIFICATION_REASON=verifier_run_failed\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_produced_sha_is_not_checked_out_head"
    )
    result = verify_runtime_task_identity(**data)
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_obsidian_provisional_rea_hold_identity_is_verified_without_resume_authority():
    data = _valid_obsidian_provisional_rea_hold()
    result = verify_runtime_task_identity(**data)
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["task_id"] == data["task_id"]
    assert result["policy_version"] == "test-only-append-v1"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["result_rows"][0]["goal_worker"].update(changed_paths=["core/obsidian.py"]),
         "Obsidian failed task evidence"),
        (lambda d: d["result_rows"][0]["post_generation_rea"].update(status="BLOCKED"),
         "Obsidian failed task evidence"),
        (lambda d: d["result_rows"][0]["rea_artifact"]["independent_verification"].update(verified_sha="0" * 40),
         "Obsidian failed task evidence"),
        (lambda d: d["result_rows"][0]["control_tower"]["orchestration"].update(allow_continue=True),
         "Obsidian failed task evidence"),
        (lambda d: d["durable_state"]["recovery_ai"]["tasks"][OBSIDIAN_TASK_ID].update(held=False),
         "durable Recovery AI HOLD"),
    ],
)
def test_obsidian_provisional_rea_hold_rejects_mismatched_evidence(mutate, message):
    data = _valid_obsidian_provisional_rea_hold()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)


def _valid_catalog_preapproved():
    data = _valid()
    admission = {
        "version": 1,
        "status": "POLICY_SKIPPED",
        "reason": "existing_approved_queue_has_priority",
        "execution_queue_cleared": False,
        "max_tasks_per_cycle": 1,
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
        "admitted_task_id": None,
    }
    result = data["result_rows"][0]
    result.pop("failure_code")
    result["failure_reason"] = "task_runtime_failed"
    result["execution_approval"].update({
        "scope": "catalog_preapproved_execution",
        "actor": "catalog-preapproved",
        "consumption": {
            "gate": "PASS",
            "reason_code": "approval_consumed_once",
            "marker_ref": "refs/heads/rsi-approval-consumed/" + "c" * 64,
            "marker_sha": BASE_SHA,
        },
    })
    result["recovery_ai"]["decision"].update({
        "reason": "repair_budget_exhausted",
    })
    result["rea"] = {
        "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": BASE_SHA,
        "scanner_status": "PASS", "finding_count": 0,
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }
    result["control_tower"] = {"orchestration": {
        "phase": "HOLD", "next_action": "HOLD_FOR_REVIEW",
        "reason_code": "recovery_ai_requires_hold", "allow_continue": False,
        "repair_executed": False,
    }}
    data["admission"] = admission
    data["failure_log"] = "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"
    data["durable_state"]["recovery_ai"]["tasks"][TASK_ID].update({
        "last_category": "unknown",
        "last_decision_action": "HOLD",
        "last_decision_reason": "repair_budget_exhausted",
    })
    return data


def test_catalog_preapproved_task_identity_is_verified_without_authority():
    result = verify_runtime_task_identity(**_valid_catalog_preapproved())
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["policy_version"] == "catalog-preapproved"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["admission"].update(reason="different_skip"), "catalog preapproval skip receipt"),
        (lambda d: d["result_rows"][0]["execution_approval"]["consumption"].update(marker_sha="0" * 40),
         "catalog-preapproved failed task evidence"),
        (lambda d: d["result_rows"][0]["rea"].update(hold_clear_authorized=True),
         "catalog-preapproved failed task evidence"),
        (lambda d: d["durable_state"]["recovery_ai"]["tasks"][TASK_ID].update(held=False),
         "durable Recovery AI HOLD"),
    ],
)
def test_catalog_preapproved_resume_evidence_rejects_mismatch(mutate, message):
    data = _valid_catalog_preapproved()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)

def test_agent_events_catalog_preapproved_task_id_is_accepted_for_review_registration():
    data = _valid_catalog_preapproved()
    task_id = "review-agent-events-task-id-validation-20261229"
    data["task_id"] = task_id
    data["runtime_queue"]["tasks"][0]["id"] = task_id
    data["runtime_catalog"]["tasks"][0]["id"] = task_id
    result = data["result_rows"][0]
    result["task_id"] = task_id
    result["execution_approval"]["task_id"] = task_id
    result["recovery_ai"]["decision"]["task_id"] = task_id
    old_task = data["durable_state"]["recovery_ai"]["tasks"].pop(TASK_ID)
    data["durable_state"]["recovery_ai"]["tasks"][task_id] = old_task
    verified = verify_runtime_task_identity(**data)
    assert verified["task_id"] == task_id
    assert verified["hold_preserved"] is True
    assert verified["hold_clear_authorized"] is False


@pytest.mark.parametrize(("field", "value"), [("version", True), ("max_tasks_per_cycle", True)])
def test_catalog_preapproved_identity_rejects_boolean_integer_fields(field, value):
    data = _valid_catalog_preapproved()
    data["admission"] = {
        "version": 1,
        "policy_version": "test-only-append-v1",
        "status": "POLICY_SKIPPED",
        "reason": "analyzer_did_not_report_reviewable_candidates",
        "admitted_task_id": None,
        "max_tasks_per_cycle": 1,
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
        "execution_queue_cleared": False,
        "execution_scope": "one_test_file_append_only",
    }
    data["admission"][field] = value
    with pytest.raises(ValueError, match="catalog preapproval skip receipt"):
        verify_runtime_task_identity(**data)


def test_catalog_preapproved_identity_accepts_exact_generated_analyzer_skip_receipt():
    data = _valid_catalog_preapproved()
    data["admission"] = {
        "version": 1,
        "policy_version": "test-only-append-v1",
        "status": "POLICY_SKIPPED",
        "reason": "analyzer_did_not_report_reviewable_candidates",
        "admitted_task_id": None,
        "max_tasks_per_cycle": 1,
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
        "execution_queue_cleared": False,
        "execution_scope": "one_test_file_append_only",
    }
    result = verify_runtime_task_identity(**data)
    assert result["policy_version"] == "catalog-preapproved"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False

def test_catalog_preapproved_identity_accepts_exact_legacy_analyzer_report_missing_receipt():
    data = _valid_catalog_preapproved()
    data["admission"] = {
        "version": 1,
        "policy_version": "test-only-append-v1",
        "status": "POLICY_SKIPPED",
        "reason": "analyzer_report_missing",
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
    }
    result = verify_runtime_task_identity(**data)
    assert result["policy_version"] == "catalog-preapproved"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_authenticated_workflow_dispatch_approval_binds_exact_failed_task_without_authority():
    data = _agent_events_invalid_evidence_failure()
    task_id = "review-agent-events-task-id-validation-20261229"
    verified = verify_runtime_task_identity(**data)
    assert verified["task_id"] == task_id
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


def test_authenticated_workflow_dispatch_approval_rejects_unbound_actor():
    data = _valid_catalog_preapproved()
    approval = data["result_rows"][0]["execution_approval"]
    approval.update({
        "scope": "execution",
        "actor": "untrusted-actor",
        "reason_code": "authenticated_workflow_dispatch_approval",
    })
    with pytest.raises(ValueError, match="catalog-preapproved failed task evidence"):
        verify_runtime_task_identity(**data)


@pytest.mark.parametrize(
    ("scope", "actor"),
    [
        ("catalog_preapproved_execution", "nonkun12"),
        ("execution", "catalog-preapproved"),
    ],
)
def test_authenticated_dispatch_approval_rejects_mismatched_scope_actor(scope, actor):
    data = _valid_catalog_preapproved()
    approval = data["result_rows"][0]["execution_approval"]
    approval.update({
        "scope": scope,
        "actor": actor,
        "reason_code": "authenticated_workflow_dispatch_approval",
    })
    with pytest.raises(ValueError, match="catalog-preapproved failed task evidence"):
        verify_runtime_task_identity(**data)


def _agent_events_invalid_evidence_failure():
    data = _valid_catalog_preapproved()
    task_id = "review-agent-events-task-id-validation-20261229"
    data["task_id"] = task_id
    data["runtime_queue"]["tasks"][0]["id"] = task_id
    data["runtime_catalog"]["tasks"][0]["id"] = task_id
    result = data["result_rows"][0]
    result["task_id"] = task_id
    result["failure_reason"] = "goal_worker_candidate_evidence_invalid"
    result["failure_code"] = "invalid_failure_code_evidence"
    approval = result["execution_approval"]
    approval.update({
        "scope": "execution",
        "actor": "nonkun12",
        "reason_code": "authenticated_workflow_dispatch_approval",
        "task_id": task_id,
    })
    result["recovery_ai"]["decision"].update({
        "task_id": task_id,
        "reason": "non_repairable_failure",
    })
    old_record = data["durable_state"]["recovery_ai"]["tasks"].pop(TASK_ID)
    old_record.update({
        "last_category": "invalid_evidence",
        "last_decision_action": "HOLD",
        "last_decision_reason": "non_repairable_failure",
    })
    data["durable_state"]["recovery_ai"]["tasks"][task_id] = old_record
    return data


def test_agent_events_invalid_evidence_hold_is_eligible_for_review_registration_without_authority():
    verified = verify_runtime_task_identity(**_agent_events_invalid_evidence_failure())
    assert verified["task_id"] == "review-agent-events-task-id-validation-20261229"
    assert verified["policy_version"] == "authenticated-workflow-dispatch"
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


def test_agent_events_invalid_evidence_review_registration_rejects_wrong_failure_code():
    data = _agent_events_invalid_evidence_failure()
    data["result_rows"][0]["failure_code"] = "invalid_task"
    with pytest.raises(ValueError, match="authenticated dispatch failure evidence"):
        verify_runtime_task_identity(**data)

def test_authenticated_dispatch_rejects_catalog_failure_shape():
    data = _agent_events_invalid_evidence_failure()
    result = data["result_rows"][0]
    result["failure_reason"] = "task_runtime_failed"
    result.pop("failure_code")
    result["recovery_ai"]["decision"]["reason"] = "repair_budget_exhausted"
    with pytest.raises(ValueError, match="authenticated dispatch failure evidence"):
        verify_runtime_task_identity(**data)


def test_catalog_preapproval_rejects_authenticated_dispatch_failure_shape():
    data = _agent_events_invalid_evidence_failure()
    approval = data["result_rows"][0]["execution_approval"]
    approval.update({
        "scope": "catalog_preapproved_execution",
        "actor": "catalog-preapproved",
    })
    with pytest.raises(ValueError, match="catalog-preapproved failed task evidence"):
        verify_runtime_task_identity(**data)

OBSIDIAN_TASK_ID = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"


def _valid_obsidian_policy_admitted():
    data = _valid()
    instruction = (
        "tests/test_obsidian.py のみに、新しい固有名の pytest 回帰テストを1件だけ追加してください。"
        "ObsidianVault.search_notes が不正な UTF-8 を安全にスキップすることを検証します。"
    )
    paths = ["tests/test_obsidian.py"]
    task = {"id": OBSIDIAN_TASK_ID, "instruction": instruction, "allowed_paths": paths}
    data["task_id"] = OBSIDIAN_TASK_ID
    data["failure_run_id"] = 52715064374
    data["runtime_queue"]["tasks"] = [task]
    data["runtime_catalog"]["tasks"] = [{**task, "execution_approved": True}]
    data["runtime_catalog_bytes"] = json.dumps(
        data["runtime_catalog"], ensure_ascii=False, separators=(",", ":")
    ).encode()
    instruction_digest = hashlib.sha256(instruction.encode()).hexdigest()
    paths_digest = hashlib.sha256(
        json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    data["admission"] = {
        "version": 1,
        "policy_version": "test-only-append-v1",
        "status": "POLICY_ADMITTED",
        "admitted_task_id": OBSIDIAN_TASK_ID,
        "base_sha": BASE_SHA,
        "admitted_catalog_sha256": hashlib.sha256(data["runtime_catalog_bytes"]).hexdigest(),
        "admitted_allowed_path": "tests/test_obsidian.py",
        "admitted_source_path": "core/obsidian.py",
        "admitted_source_function": "ObsidianVault.search_notes",
        "exact_task_dispatch": True,
        "execution_approved": True,
        "max_tasks": 1,
        "local_model_inference_verified": True,
        "local_model_provider": "litert-lm",
        "local_model_name": "gemma4-e2b",
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
    }
    data["failure_run"]["id"] = data["failure_run_id"]
    result = data["result_rows"][0]
    result.update({
        "task_id": OBSIDIAN_TASK_ID,
        "failure_code": "invalid_change_count_repair_failed",
        "failure_reason": "worker_execution_not_patch_ready",
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
    })
    result["execution_approval"].update({
        "actor": f"policy-admission-run-{data['failure_run_id']}",
        "reason_code": "run_local_test_policy_admission",
        "task_id": OBSIDIAN_TASK_ID,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
    })
    result["execution_approval"]["consumption"] = {
        "gate": "PASS",
        "reason_code": "approval_consumed_once",
        "marker_ref": "refs/heads/rsi-approval-consumed/" + "c" * 64,
        "marker_sha": BASE_SHA,
    }
    result["recovery_ai"]["decision"]["task_id"] = OBSIDIAN_TASK_ID
    result["rea"] = {
        "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": BASE_SHA,
        "scanner_status": "PASS", "finding_count": 0,
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }
    result["control_tower"] = {"orchestration": {
        "phase": "HOLD", "next_action": "HOLD_FOR_REVIEW",
        "reason_code": "recovery_ai_requires_hold", "allow_continue": False,
        "repair_executed": False,
    }}
    record = data["durable_state"]["recovery_ai"]["tasks"].pop(TASK_ID)
    data["durable_state"]["recovery_ai"]["tasks"][OBSIDIAN_TASK_ID] = record
    data["failure_log"] = (
        f"selected_task_id={OBSIDIAN_TASK_ID}\\n"
        "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"
    )
    return data


def test_exact_obsidian_policy_admission_is_verified_for_review_registration_only():
    verified = verify_runtime_task_identity(**_valid_obsidian_policy_admitted())
    assert verified["task_id"] == OBSIDIAN_TASK_ID
    assert verified["failure_run_id"] == 52715064374
    assert verified["policy_version"] == "test-only-append-v1"
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["admission"].update(local_model_inference_verified=False),
         "Obsidian runtime task scope"),
        (lambda d: d["result_rows"][0]["execution_approval"].update(actor="policy-admission-run-1"),
         "Obsidian failed task evidence"),
        (lambda d: d["result_rows"][0]["rea"].update(patch_authorized=True),
         "Obsidian failed task evidence"),
        (lambda d: d.update(failure_log="MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"),
         "failed run log"),
    ],
)
def test_obsidian_resume_identity_rejects_unbound_or_unsafe_evidence(mutate, message):
    data = _valid_obsidian_policy_admitted()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)



def test_obsidian_verified_candidate_after_global_hold_read_failure_is_reviewable_without_authority():
    data = _valid_obsidian_provisional_rea_hold()
    row = data["result_rows"][0]
    row["finalization_state"] = "FINALIZED_PENDING_REVIEW"
    row["finalization_failure_reason"] = None
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": f"rea-candidate/{data['failure_run_id']}",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 88,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "Global HOLD state could not be re-read after independent verification\\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )
    result = verify_runtime_task_identity(**data)
    assert result["status"] == "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY"
    assert result["hold_preserved"] is True
    assert result["execution_authorized"] is False
    assert result["hold_clear_authorized"] is False


def _valid_render_client_worker_failure():
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    base_sha = "4" * 40
    fingerprint = "b" * 64
    instruction = (
        "tests/test_render_client.py のみに、新しい固有名の pytest 回帰テストを1件だけ末尾に追加してください。"
        "対象実装は render_client.wait_for_service_running です。"
        "サービス状態が timeout_sec の期限を超えても suspended のままの場合、期限判定で RuntimeError を送出してください。"
    )
    paths = ["tests/test_render_client.py"]
    task = {"id": task_id, "instruction": instruction, "allowed_paths": paths}
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    catalog_bytes = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode()
    instruction_digest = hashlib.sha256(instruction.encode()).hexdigest()
    paths_digest = hashlib.sha256(json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    admission = {
        "version": 1, "status": "POLICY_ADMITTED", "policy_version": "test-only-append-v1",
        "admitted_task_id": task_id, "base_sha": base_sha,
        "admitted_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
        "admitted_allowed_path": paths[0], "persistent_catalog_modified": False,
        "durable_state_modified": False, "held_tasks_resumed": False,
        "admitted_source_path": "render_client.py",
        "admitted_source_function": "wait_for_service_running",
        "exact_task_dispatch": True, "execution_approved": True, "max_tasks": 1,
        "local_model_provider": "litert-lm", "local_model_name": "gemma4-e2b",
        "local_model_inference_verified": True,
    }
    result = {
        "task_id": task_id, "status": "FAIL", "exit_code": 1, "child_exit_code": 1,
        "base_sha": base_sha, "produced_sha": base_sha,
        "instruction_sha256": instruction_digest, "allowed_paths_sha256": paths_digest,
        "failure_reason": "worker_execution_not_patch_ready",
        "failure_evidence": {
            "reason_code": "worker_execution_not_patch_ready",
            "exception_class": "WorkerSandboxError", "raw_output_included": False,
        },
        "execution_approval": {
            "gate": "PASS", "reason_code": "run_local_test_policy_admission",
            "execution_authorized": True, "scope": "run_local_test_policy",
            "actor": "policy-admission-run-77", "task_id": task_id,
            "instruction_sha256": instruction_digest, "allowed_paths_sha256": paths_digest,
            "base_sha": base_sha,
            "consumption": {
                "gate": "PASS", "reason_code": "approval_consumed_once",
                "marker_ref": "refs/heads/rsi-approval-consumed/" + "c" * 64,
                "marker_sha": base_sha,
            },
        },
        "rea": {
            "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": base_sha,
            "scanner_status": "PASS", "finding_count": 0,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "recovery_ai": {
            "recorded": True, "status": "FAIL",
            "decision": {
                "action": "HOLD", "reason": "repair_budget_exhausted",
                "task_id": task_id, "fingerprint": fingerprint,
            },
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": "HOLD", "next_action": "HOLD_FOR_REVIEW",
                "reason_code": "recovery_ai_requires_hold", "allow_continue": False,
                "task_id": task_id, "repair_executed": False,
            },
        },
    }
    return {
        "task_id": task_id, "failure_run_id": 77,
        "runtime_queue": {"version": 1, "max_tasks_per_run": 1, "tasks": [task]},
        "runtime_catalog": catalog, "runtime_catalog_bytes": catalog_bytes,
        "admission": admission, "result_rows": [result],
        "failure_run": {
            "id": 77, "run_attempt": 1,
            "path": ".github/workflows/distributed-autonomous-loop.yml",
            "conclusion": "failure", "head_sha": base_sha,
            "repository": {"full_name": "nonkun12/line-bot"},
        },
        "failure_log": "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1",
        "durable_state": {"recovery_ai": {"tasks": {task_id: {
            "held": True, "last_category": "unknown",
            "last_decision_action": "HOLD",
            "last_decision_reason": "repair_budget_exhausted",
            "last_fingerprint": fingerprint,
        }}}},
    }


def test_render_client_worker_failure_identity_is_verified_without_resume_authority():
    data = _valid_render_client_worker_failure()
    verified = verify_runtime_task_identity(**data)
    assert verified["task_id"] == data["task_id"]
    assert verified["failure_run_id"] == 77
    assert verified["policy_version"] == "test-only-append-v1"
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["runtime_queue"]["tasks"][0].update(allowed_paths=["tests/test_other.py"]),
         "differs from its admitted catalog"),
        (lambda d: d["admission"].update(admitted_source_function="other"),
         "Render client runtime task scope"),
        (lambda d: d["result_rows"][0]["failure_evidence"].update(exception_class="RuntimeError"),
         "Render client failed task evidence"),
        (lambda d: d["result_rows"][0]["execution_approval"]["consumption"].update(marker_sha="0" * 40),
         "Render client failed task evidence"),
        (lambda d: d["result_rows"][0]["recovery_ai"]["decision"].update(fingerprint="0" * 64),
         "durable Recovery AI HOLD"),
        (lambda d: d["result_rows"][0]["rea"].update(hold_clear_authorized=True),
         "Render client failed task evidence"),
        (lambda d: d["result_rows"][0]["control_tower"]["orchestration"].update(allow_continue=True),
         "Render client failed task evidence"),
    ],
)
def test_render_client_worker_failure_identity_rejects_mismatched_evidence(mutate, message):
    data = _valid_render_client_worker_failure()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)


def _valid_http_error_provisional_rea_hold():
    data = _valid_obsidian_provisional_rea_hold()
    task_id = "review-coverage-gap-f421571328"
    instruction = (
        "tests/test_universal_app_builder.py のみに新しい固有名の回帰テストを1件追加してください。"
        "scripts/universal_app_builder.py の github_api が urllib.error.HTTPError を受けたとき、"
        "HTTP status code と応答本文（最大1000文字）を含む RuntimeError に変換し、"
        "元のHTTPErrorを __cause__ として保持することをモックで検証してください。"
        "ネットワーク通信、シークレット参照、OS操作は禁止。実装ファイルや既存テストを変更せず、"
        "指定テストファイルへの追記1件だけにしてください。マージ・デプロイは禁止。"
    )
    paths = ["tests/test_universal_app_builder.py"]
    task = {"id": task_id, "instruction": instruction, "allowed_paths": paths}
    data["task_id"] = task_id
    data["failure_run_id"] = 53204257816
    data["runtime_queue"]["tasks"] = [task]
    data["runtime_catalog"]["tasks"] = [{**task, "execution_approved": True}]
    data["runtime_catalog_bytes"] = json.dumps(
        data["runtime_catalog"], ensure_ascii=False, separators=(",", ":")
    ).encode()
    instruction_digest = hashlib.sha256(instruction.encode()).hexdigest()
    paths_digest = hashlib.sha256(
        json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    data["admission"] = {
        "version": 1,
        "policy_version": "test-only-append-v1",
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "base_sha": BASE_SHA,
        "admitted_catalog_sha256": hashlib.sha256(data["runtime_catalog_bytes"]).hexdigest(),
        "admitted_allowed_path": paths[0],
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
        "admitted_source_path": "scripts/universal_app_builder.py",
        "admitted_source_function": "github_api",
        "exact_task_dispatch": True,
        "execution_approved": True,
        "max_tasks": 1,
        "local_model_provider": "litert-lm",
        "local_model_name": "gemma4-e2b",
        "local_model_inference_verified": True,
        # The historical exact-owner receipt omitted execution_scope. This
        # fixture intentionally preserves that schema for bounded backfill.
    }
    row = data["result_rows"][0]
    row.update({
        "task_id": task_id,
        "status": "BLOCKED",
        "exit_code": 1,
        "child_exit_code": 84,
        "failure_reason": "rea_artifact_hold",
        "base_sha": BASE_SHA,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
        "provisional": True,
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "finalization_failure_reason": None,
        "task_completed": False,
        "review_state": "HUMAN_REVIEW_REQUIRED",
    })
    row["goal_worker"]["changed_paths"] = paths
    row["execution_approval"].update({
        "actor": f"policy-admission-run-{data['failure_run_id']}",
        "task_id": task_id,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
    })
    row["recovery_ai"]["decision"].update({
        "task_id": task_id,
        "requires_human": True,
    })
    row["recovery_ai"]["independent_verification"] = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_branch": f"rea-candidate/{data['failure_run_id']}",
        "candidate_sha": row["produced_sha"],
        "verification_run_id": 53204501111,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
    }
    row["control_tower"]["orchestration"]["task_id"] = task_id
    data["failure_run"]["id"] = data["failure_run_id"]
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: new_test_must_not_add_imports"
    )
    record = data["durable_state"]["recovery_ai"]["tasks"].pop(OBSIDIAN_TASK_ID)
    record.update({
        "last_category": "invalid_evidence",
        "last_decision_action": "HOLD",
        "last_decision_reason": "non_repairable_failure",
    })
    data["durable_state"]["recovery_ai"]["tasks"][task_id] = record
    return data


def test_http_error_policy_admission_with_legacy_scope_receipt_is_reviewable_without_authority():
    data = _valid_http_error_provisional_rea_hold()
    verified = verify_runtime_task_identity(**data)
    assert verified["task_id"] == data["task_id"]
    assert verified["failure_run_id"] == data["failure_run_id"]
    assert verified["policy_version"] == "test-only-append-v1"
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["admission"].update(execution_scope="unbounded"),
         "policy admission receipt"),
        (lambda d: d["admission"].update(admitted_source_function="other"),
         "HTTPError runtime task scope"),
        (lambda d: d["result_rows"][0]["goal_worker"].update(changed_paths=["core/unrelated.py"]),
         "HTTPError failed task evidence"),
        (lambda d: d["result_rows"][0]["rea_artifact"].update(hold_clear_authorized=True),
         "HTTPError failed task evidence"),
        (lambda d: d["result_rows"][0]["recovery_ai"]["independent_verification"].update(
            recovery_ai_resume_authorized=True
        ), "HTTPError failed task evidence"),
        (lambda d: d.update(failure_log="MINIMAL_LOOP:HALT task=other"),
         "HTTPError failed task evidence"),
    ],
)
def test_http_error_resume_identity_rejects_unbound_or_unsafe_evidence(mutate, message):
    data = _valid_http_error_provisional_rea_hold()
    mutate(data)
    with pytest.raises(ValueError, match=message):
        verify_runtime_task_identity(**data)


def test_http_error_verified_candidate_pending_human_review_identity_is_verified_without_authority():
    data = _valid_http_error_provisional_rea_hold()
    row = data["result_rows"][0]
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required"
    )

    verified = verify_runtime_task_identity(**data)

    assert verified["task_id"] == data["task_id"]
    assert verified["failure_run_id"] == data["failure_run_id"]
    assert verified["hold_preserved"] is True
    assert verified["execution_authorized"] is False
    assert verified["hold_clear_authorized"] is False


def test_http_error_pending_review_identity_rejects_missing_finalization_reason():
    data = _valid_http_error_provisional_rea_hold()
    row = data["result_rows"][0]
    data["failure_log"] = (
        f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{data['failure_run_id']} sha={row['produced_sha']}\\n"
        "REA_INDEPENDENT_VERIFICATION=DISPATCHED\\n"
        "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required\\n"
        "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW\\n"
        "REA_TASK_FINALIZATION_REASON=unexpected"
    )

    with pytest.raises(ValueError, match="HTTPError failed task evidence"):
        verify_runtime_task_identity(**data)
