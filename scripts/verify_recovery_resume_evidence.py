"""Fail-closed verifier for evidence required before Recovery AI resume review.

This command validates GitHub Actions run metadata and downloaded receipts. It
never changes durable state and never grants execution, patch, HOLD-clear, merge,
or deploy authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


REPOSITORY = "nonkun12/line-bot"
REPOSITORY_ID = 1287811740
FAILURE_WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
PYTEST_WORKFLOW = ".github/workflows/pytest.yml"
REA_WORKFLOW = ".github/workflows/rea-independent-verification.yml"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")


def _read_json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("evidence JSON unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError("evidence JSON must be an object")
    return value


def _check_run(
    run: dict[str, Any], *, run_id: int, workflow_path: str,
    conclusion: str, expected_sha: str | None = None,
) -> None:
    if type(run.get("id")) is not int or run["id"] != run_id:
        raise ValueError("workflow run ID mismatch")
    if run.get("path") != workflow_path:
        raise ValueError("workflow path mismatch")
    if run.get("conclusion") != conclusion:
        raise ValueError("workflow conclusion is not acceptable")
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("workflow run attempt missing or invalid")
    repository = run.get("repository")
    repository_is_trusted = (
        isinstance(repository, dict)
        and (
            (
                repository.get("id") == REPOSITORY_ID
                and repository.get("name") == "line-bot"
            )
            or repository.get("full_name") == REPOSITORY
        )
    )
    if not repository_is_trusted:
        raise ValueError("workflow repository mismatch")
    if expected_sha is not None and run.get("head_sha") != expected_sha:
        raise ValueError("workflow commit SHA mismatch")



def _is_exact_execution_approval(
    approval: Any, *, task_id: str, base_sha: str, instruction_digest: str,
    paths_digest: str, failure_run_id: int,
    failure_catalog: dict[str, Any] | None,
) -> bool:
    """Bind supported approval formats to the exact run and original catalog."""
    if not isinstance(approval, dict):
        return False
    consumption = approval.get("consumption")
    common = (
        approval.get("gate") == "PASS"
        and approval.get("task_id") == task_id
        and approval.get("base_sha") == base_sha
        and approval.get("instruction_sha256") == instruction_digest
        and approval.get("allowed_paths_sha256") == paths_digest
        and approval.get("execution_authorized") is True
        and isinstance(consumption, dict)
        and consumption.get("gate") == "PASS"
        and consumption.get("reason_code") == "approval_consumed_once"
        and consumption.get("marker_sha") == base_sha
        and isinstance(consumption.get("marker_ref"), str)
        and re.fullmatch(r"refs/heads/rsi-approval-consumed/[0-9a-f]{64}", consumption["marker_ref"]) is not None
    )
    if not common:
        return False
    if (
        approval.get("scope") == "run_local_test_policy"
        and approval.get("actor") == f"policy-admission-run-{failure_run_id}"
        and approval.get("reason_code") == "run_local_test_policy_admission"
    ):
        return True
    if not (
        approval.get("scope") == "catalog_preapproved_execution"
        and approval.get("actor") == "catalog-preapproved"
        and approval.get("reason_code") == "reviewed_catalog_preapproval"
        and isinstance(failure_catalog, dict)
    ):
        return False
    tasks = failure_catalog.get("tasks")
    if not isinstance(tasks, list):
        return False
    matches = [item for item in tasks if isinstance(item, dict) and item.get("id") == task_id]
    if len(matches) != 1:
        return False
    task = matches[0]
    instruction, allowed_paths = task.get("instruction"), task.get("allowed_paths")
    if (
        task.get("execution_approved") is not True
        or not isinstance(instruction, str)
        or not isinstance(allowed_paths, list)
        or not allowed_paths
        or any(not isinstance(path, str) or not path for path in allowed_paths)
        or len(set(allowed_paths)) != len(allowed_paths)
    ):
        return False
    instruction_hash = hashlib.sha256(instruction.encode('utf-8')).hexdigest()
    paths_hash = hashlib.sha256(
        json.dumps(allowed_paths, separators=(',', ':')).encode('utf-8')
    ).hexdigest()
    return instruction_digest == instruction_hash and paths_digest == paths_hash



def _is_provisional_rea_hold_result(
    result: dict[str, Any],
    *,
    task_id: str,
    failure_run_id: int,
    base_sha: str,
    fingerprint: str,
    failure_log: str,
) -> bool:
    """Validate the exact task result blocked only at provisional REA handoff."""
    approval = result.get("execution_approval")
    consumption = approval.get("consumption") if isinstance(approval, dict) else None
    worker = result.get("goal_worker")
    postgen = result.get("post_generation_rea")
    rea_artifact = result.get("rea_artifact")
    independent = (
        rea_artifact.get("independent_verification")
        if isinstance(rea_artifact, dict) else None
    )
    recovery_result = result.get("recovery_ai")
    recovery_independent = (
        recovery_result.get("independent_verification")
        if isinstance(recovery_result, dict) else None
    )
    decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
    tower = result.get("control_tower")
    orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
    instruction_digest = result.get("instruction_sha256")
    paths_digest = result.get("allowed_paths_sha256")
    return (
        task_id == "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
        and bool(SHA_RE.fullmatch(base_sha))
        and result.get("task_id") == task_id
        and result.get("status") == "BLOCKED"
        and result.get("exit_code") == 1
        and result.get("child_exit_code") == 84
        and result.get("failure_reason") == "rea_artifact_hold"
        and result.get("base_sha") == base_sha
        and isinstance(result.get("produced_sha"), str)
        and SHA_RE.fullmatch(result["produced_sha"]) is not None
        and result.get("provisional") is True
        and (
            (
                result.get("finalization_state") == "FINALIZED_BLOCKED"
                and result.get("finalization_failure_reason") in {
                    "independent_verification_or_finalization_guard_blocked", "verifier_run_failed"
                }
            )
            or (
                result.get("finalization_state") == "FINALIZED_PENDING_REVIEW"
                and result.get("finalization_failure_reason") is None
                and isinstance(recovery_independent, dict)
                and recovery_independent.get("status") == "VERIFIED_PENDING_REVIEW"
                and recovery_independent.get("candidate_branch") == f"rea-candidate/{failure_run_id}"
                and recovery_independent.get("candidate_sha") == result.get("produced_sha")
                and type(recovery_independent.get("verification_run_id")) is int
                and recovery_independent.get("verification_run_id") > 0
                and all(recovery_independent.get(key) is False for key in (
                    "execution_authorized", "patch_authorized", "hold_clear_authorized",
                    "merge_deploy_authorized", "recovery_ai_resume_authorized"
                ))
            )
        )
        and result.get("task_completed") is False
        and isinstance(result.get("run_nonce"), str)
        and re.fullmatch(r"[0-9a-f]{32}", result["run_nonce"]) is not None
        and isinstance(instruction_digest, str)
        and FINGERPRINT_RE.fullmatch(instruction_digest) is not None
        and isinstance(paths_digest, str)
        and FINGERPRINT_RE.fullmatch(paths_digest) is not None
        and isinstance(approval, dict)
        and approval.get("gate") == "PASS"
        and approval.get("scope") == "run_local_test_policy"
        and approval.get("actor") == f"policy-admission-run-{failure_run_id}"
        and approval.get("reason_code") == "run_local_test_policy_admission"
        and approval.get("task_id") == task_id
        and approval.get("base_sha") == base_sha
        and approval.get("instruction_sha256") == instruction_digest
        and approval.get("allowed_paths_sha256") == paths_digest
        and approval.get("execution_authorized") is True
        and isinstance(consumption, dict)
        and consumption.get("gate") == "PASS"
        and consumption.get("reason_code") == "approval_consumed_once"
        and consumption.get("marker_sha") == base_sha
        and isinstance(consumption.get("marker_ref"), str)
        and re.fullmatch(r"refs/heads/rsi-approval-consumed/[0-9a-f]{64}", consumption["marker_ref"]) is not None
        and isinstance(worker, dict)
        and worker.get("base_sha") == base_sha
        and worker.get("target_sha") == result.get("produced_sha")
        and worker.get("changed_paths") == ["tests/test_obsidian.py"]
        and isinstance(worker.get("patch_sha256"), str)
        and FINGERPRINT_RE.fullmatch(worker["patch_sha256"]) is not None
        and worker.get("isolation") == "PASS"
        and worker.get("stop_supervisor") == "PASS"
        and worker.get("rea_gate") == "PASS"
        and worker.get("execution_authorized") is False
        and worker.get("patch_authorized") is False
        and worker.get("merge_deploy_authorized") is False
        and isinstance(postgen, dict)
        and postgen.get("status") == "PASS"
        and postgen.get("base_sha") == base_sha
        and postgen.get("target_sha") == result.get("produced_sha")
        and postgen.get("diagnostic_only") is False
        and postgen.get("publish_gate_passed") is False
        and isinstance(postgen.get("diff_sha256"), str)
        and FINGERPRINT_RE.fullmatch(postgen["diff_sha256"]) is not None
        and isinstance(rea_artifact, dict)
        and rea_artifact.get("status") == "HOLD"
        and rea_artifact.get("reason_code") == "verification_incomplete"
        and rea_artifact.get("tests") == "UNKNOWN"
        and rea_artifact.get("risk") in {"LOW", "MEDIUM"}
        and rea_artifact.get("diff_scan") == "PASS"
        and rea_artifact.get("stop_state") == "INACTIVE"
        and rea_artifact.get("hold_state") == "CLEAR"
        and rea_artifact.get("changed_file_count") == 1
        and all(rea_artifact.get(key) is False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
        and isinstance(independent, dict)
        and independent.get("reason_code") == "trusted_run_metadata_missing"
        and independent.get("verification_run_id") is None
        and independent.get("verified_sha") is None
        and isinstance(recovery_result, dict)
        and recovery_result.get("recorded") is True
        and recovery_result.get("status") == "BLOCKED"
        and isinstance(decision, dict)
        and decision.get("action") == "HOLD"
        and decision.get("reason") == "non_repairable_failure"
        and decision.get("task_id") == task_id
        and decision.get("requires_human") is True
        and decision.get("fingerprint") == fingerprint
        and isinstance(tower, dict)
        and tower.get("recorded") is True
        and isinstance(orchestration, dict)
        and orchestration.get("phase") == "BLOCKED"
        and orchestration.get("next_action") == "REPORT_BLOCKED"
        and orchestration.get("reason_code") == "external_prerequisite_missing"
        and orchestration.get("allow_continue") is False
        and orchestration.get("repair_executed") is False
        and (
            (
                result.get("finalization_failure_reason") == "independent_verification_or_finalization_guard_blocked"
                and "REA_CANDIDATE=NOT_ELIGIBLE reason=candidate_execution_approval_invalid" in failure_log
                and "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_did_not_complete_successfully" in failure_log
            )
            or (
                result.get("finalization_failure_reason") == "verifier_run_failed"
                and f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{failure_run_id} sha={result.get('produced_sha')}" in failure_log
                and "REA_INDEPENDENT_VERIFICATION=DISPATCHED" in failure_log
                and "REA_VERIFICATION_RECONCILIATION=BLOCKED" in failure_log
                and "REA_VERIFICATION_REASON=verifier_run_failed" in failure_log
                and "AUTONOMOUS_TEST_POSTRUN_BLOCKED: policy_task_produced_sha_is_not_checked_out_head" in failure_log
            )
            or (
                result.get("finalization_state") == "FINALIZED_PENDING_REVIEW"
                and f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{failure_run_id} sha={result.get('produced_sha')}" in failure_log
                and "REA_INDEPENDENT_VERIFICATION=DISPATCHED" in failure_log
                and "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW" in failure_log
                and "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required" in failure_log
                and (
                            "AUTONOMOUS_TEST_POSTRUN_BLOCKED: admitted_source_function_import_missing_or_ambiguous" in failure_log
                            or (
                                "Global HOLD state could not be re-read after independent verification" in failure_log
                                and "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW" in failure_log
                                and "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required" in failure_log
                            )
                        )
            )
        )
    )


def _is_provisional_http_error_rea_hold_result(
    result: dict[str, Any],
    *,
    task_id: str,
    failure_run_id: int,
    base_sha: str,
    fingerprint: str,
    failure_log: str,
    failure_catalog: dict[str, Any] | None = None,
) -> bool:
    """Validate the exact HTTPError task blocked only at provisional REA review."""
    approval = result.get("execution_approval")
    consumption = approval.get("consumption") if isinstance(approval, dict) else None
    worker = result.get("goal_worker")
    postgen = result.get("post_generation_rea")
    rea_artifact = result.get("rea_artifact")
    artifact_independent = (
        rea_artifact.get("independent_verification")
        if isinstance(rea_artifact, dict) else None
    )
    recovery_result = result.get("recovery_ai")
    recovery_independent = (
        recovery_result.get("independent_verification")
        if isinstance(recovery_result, dict) else None
    )
    decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
    tower = result.get("control_tower")
    orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
    instruction_digest = result.get("instruction_sha256")
    paths_digest = result.get("allowed_paths_sha256")
    produced_sha = result.get("produced_sha")
    expected_branch = f"rea-candidate/{failure_run_id}"
    return (
        task_id == "review-coverage-gap-f421571328"
        and bool(SHA_RE.fullmatch(base_sha))
        and result.get("task_id") == task_id
        and result.get("status") == "BLOCKED"
        and result.get("exit_code") == 1
        and result.get("child_exit_code") == 84
        and result.get("failure_reason") == "rea_artifact_hold"
        and result.get("base_sha") == base_sha
        and isinstance(produced_sha, str)
        and SHA_RE.fullmatch(produced_sha) is not None
        and result.get("provisional") is True
        and result.get("finalization_state") == "FINALIZED_PENDING_REVIEW"
        and result.get("finalization_failure_reason") is None
        and result.get("task_completed") is False
        and isinstance(result.get("run_nonce"), str)
        and re.fullmatch(r"[0-9a-f]{32}", result["run_nonce"]) is not None
        and isinstance(instruction_digest, str)
        and FINGERPRINT_RE.fullmatch(instruction_digest) is not None
        and isinstance(paths_digest, str)
        and FINGERPRINT_RE.fullmatch(paths_digest) is not None
        and _is_exact_execution_approval(
            approval, task_id=task_id, base_sha=base_sha,
            instruction_digest=instruction_digest, paths_digest=paths_digest,
            failure_run_id=failure_run_id, failure_catalog=failure_catalog,
        )
        and isinstance(worker, dict)
        and worker.get("base_sha") == base_sha
        and worker.get("target_sha") == produced_sha
        and worker.get("changed_paths") == ["tests/test_universal_app_builder.py"]
        and isinstance(worker.get("patch_sha256"), str)
        and FINGERPRINT_RE.fullmatch(worker["patch_sha256"]) is not None
        and worker.get("isolation") == "PASS"
        and worker.get("stop_supervisor") == "PASS"
        and worker.get("rea_gate") == "PASS"
        and worker.get("execution_authorized") is False
        and worker.get("patch_authorized") is False
        and worker.get("merge_deploy_authorized") is False
        and isinstance(postgen, dict)
        and postgen.get("status") == "PASS"
        and postgen.get("base_sha") == base_sha
        and postgen.get("target_sha") == produced_sha
        and postgen.get("diagnostic_only") is False
        and postgen.get("publish_gate_passed") is False
        and isinstance(postgen.get("diff_sha256"), str)
        and FINGERPRINT_RE.fullmatch(postgen["diff_sha256"]) is not None
        and isinstance(rea_artifact, dict)
        and rea_artifact.get("status") == "HOLD"
        and rea_artifact.get("reason_code") == "verification_incomplete"
        and rea_artifact.get("tests") == "UNKNOWN"
        and rea_artifact.get("risk") in {"LOW", "MEDIUM"}
        and rea_artifact.get("diff_scan") == "PASS"
        and rea_artifact.get("stop_state") == "INACTIVE"
        and rea_artifact.get("hold_state") == "CLEAR"
        and rea_artifact.get("changed_file_count") == 1
        and all(rea_artifact.get(key) is False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
        and isinstance(artifact_independent, dict)
        and artifact_independent.get("reason_code") == "trusted_run_metadata_missing"
        and artifact_independent.get("verification_run_id") is None
        and artifact_independent.get("verified_sha") is None
        and isinstance(recovery_result, dict)
        and recovery_result.get("recorded") is True
        and recovery_result.get("status") == "BLOCKED"
        and isinstance(recovery_independent, dict)
        and recovery_independent.get("status") == "VERIFIED_PENDING_REVIEW"
        and recovery_independent.get("candidate_branch") == expected_branch
        and recovery_independent.get("candidate_sha") == produced_sha
        and type(recovery_independent.get("verification_run_id")) is int
        and recovery_independent.get("verification_run_id") > 0
        and all(recovery_independent.get(key) is False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "merge_deploy_authorized", "recovery_ai_resume_authorized"
        ))
        and isinstance(decision, dict)
        and decision.get("action") == "HOLD"
        and decision.get("reason") == "non_repairable_failure"
        and decision.get("task_id") == task_id
        and decision.get("requires_human") is True
        and decision.get("fingerprint") == fingerprint
        and isinstance(tower, dict)
        and tower.get("recorded") is True
        and isinstance(orchestration, dict)
        and orchestration.get("phase") == "BLOCKED"
        and orchestration.get("next_action") == "REPORT_BLOCKED"
        and orchestration.get("reason_code") == "external_prerequisite_missing"
        and orchestration.get("allow_continue") is False
        and orchestration.get("repair_executed") is False
        and f"REA_CANDIDATE=PUBLISHED branch={expected_branch} sha={produced_sha}" in failure_log
        and "REA_INDEPENDENT_VERIFICATION=DISPATCHED" in failure_log
        and "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW" in failure_log
        and "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required" in failure_log
        and (
            "Global HOLD state could not be re-read after independent verification" in failure_log
            or (
                "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW" in failure_log
                and "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required" in failure_log
            )
        )
    )


def validate_resume_evidence(
    *,
    task_id: str,
    repair_sha: str,
    failure_run_id: int,
    pytest_run_id: int,
    rea_run_id: int,
    confirm_cause_fixed: bool,
    durable_state: dict[str, Any],
    failure_run: dict[str, Any],
    failure_log: str,
    pytest_run: dict[str, Any],
    pytest_receipt: dict[str, Any],
    rea_run: dict[str, Any],
    rea_receipt: dict[str, Any],
    failure_results: list[dict[str, Any]] | None = None,
    failure_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate one task's failure, exact-SHA test and REA evidence."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
        raise ValueError("invalid task ID")
    if not SHA_RE.fullmatch(repair_sha):
        raise ValueError("repair SHA invalid")
    if confirm_cause_fixed is not True:
        raise ValueError("explicit cause-fixed human confirmation is required")
    if len({failure_run_id, pytest_run_id, rea_run_id}) != 3:
        raise ValueError("evidence run IDs must be distinct")

    recovery = durable_state.get("recovery_ai")
    tasks = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = tasks.get(task_id) if isinstance(tasks, dict) else None
    if not isinstance(record, dict):
        raise ValueError("durable task recovery record missing")
    review_only = (
        task_id == "review-coverage-gap-d899162953"
        and record.get("held") is True
        and record.get("resume_requires_review", False) is False
        and record.get("owner_review_state") == "OWNER_REVIEWED"
        and isinstance(record.get("owner_reviewed_repair_sha"), str)
        and record.get("owner_reviewed_repair_sha") == repair_sha
    )
    review_pending = record.get("held") is False and record.get("resume_requires_review") is True
    review_completed_unbound = (
        record.get("held") is False
        and record.get("resume_requires_review") is False
        and isinstance(record.get("resume_reviewed_at"), str)
        and bool(record.get("resume_reviewed_at"))
        and "resume_reviewed_evidence_status" not in record
    )
    if not (review_only or review_pending or review_completed_unbound):
        raise ValueError("task is not awaiting or eligible for evidence backfill")
    fingerprint = record.get("last_fingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT_RE.fullmatch(fingerprint):
        raise ValueError("durable failure fingerprint missing or invalid")

    _check_run(
        failure_run, run_id=failure_run_id,
        workflow_path=FAILURE_WORKFLOW, conclusion="failure",
    )
    halt_marker = f"MINIMAL_LOOP:HALT task={task_id}"
    if halt_marker in failure_log:
        if fingerprint not in failure_log:
            raise ValueError("durable failure fingerprint mismatch")
    elif "MINIMAL_LOOP:HALT task=" in failure_log:
        raise ValueError("exact task halted marker mismatch")
    else:
        # The Loop stores task-scoped failure identity in its attempt-scoped
        # minimal-loop artifact. The outer Actions log may contain only a
        # generic child-runner HALT marker, so bind the exact JSONL record to
        # the durable Recovery AI provenance instead of rejecting valid proof.
        matching_results = [
            item for item in (failure_results or [])
            if isinstance(item, dict) and item.get("task_id") == task_id
        ]
        if len(matching_results) != 1:
            raise ValueError("failure artifact does not prove exactly one result for the task")
        result = matching_results[0]
        recovery_result = result.get("recovery_ai")
        decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
        provenance = record.get("failure_provenance")
        provisional_rea_hold = (
            _is_provisional_rea_hold_result(
                result,
                task_id=task_id,
                failure_run_id=failure_run_id,
                base_sha=failure_run.get("head_sha", ""),
                fingerprint=fingerprint,
                failure_log=failure_log,
            )
            or _is_provisional_http_error_rea_hold_result(
                result,
                task_id=task_id,
                failure_run_id=failure_run_id,
                base_sha=failure_run.get("head_sha", ""),
                fingerprint=fingerprint,
                failure_log=failure_log,
                failure_catalog=failure_catalog,
            )
        )
        if not provisional_rea_hold and (
            not isinstance(provenance, dict)
            or provenance.get("source_run_id") != failure_run_id
            or provenance.get("source_run_attempt") != failure_run.get("run_attempt")
            or provenance.get("result_status") != "FAIL"
            or result.get("status") != "FAIL"
            or type(result.get("exit_code")) is not int
            or result.get("exit_code") == 0
            or provenance.get("exit_code") != result.get("exit_code")
            or result.get("base_sha") != failure_run.get("head_sha")
            or provenance.get("base_sha") != result.get("base_sha")
            or provenance.get("produced_sha") != result.get("produced_sha")
            or not isinstance(recovery_result, dict)
            or recovery_result.get("recorded") is not True
            or recovery_result.get("status") != "FAIL"
            or not isinstance(decision, dict)
            or decision.get("action") != "HOLD"
            or decision.get("task_id") != task_id
            or decision.get("requires_human") is not True
            or decision.get("fingerprint") != fingerprint
        ):
            raise ValueError("failure artifact does not bind task, run, and durable fingerprint")

    _check_run(
        pytest_run, run_id=pytest_run_id, workflow_path=PYTEST_WORKFLOW,
        conclusion="success", expected_sha=repair_sha,
    )
    if (
        pytest_receipt.get("schema_version") != 1
        or pytest_receipt.get("receipt_type") != "pytest_verification"
        or type(pytest_receipt.get("run_attempt")) is not int
        or pytest_receipt.get("run_attempt") != pytest_run.get("run_attempt")
        or pytest_receipt.get("run_id") != pytest_run_id
        or pytest_receipt.get("repository") != REPOSITORY
        or pytest_receipt.get("workflow") != "Pytest"
        or pytest_receipt.get("verified_sha") != repair_sha
        or pytest_receipt.get("test_outcome") != "SUCCESS"
        or pytest_receipt.get("job_outcome") != "SUCCESS"
        or pytest_receipt.get("test_success") is not True
    ):
        raise ValueError("pytest receipt provenance or outcome invalid")
    if not isinstance(pytest_receipt.get("workflow_ref"), str) or (
        f"{REPOSITORY}/{PYTEST_WORKFLOW}@" not in pytest_receipt["workflow_ref"]
    ):
        raise ValueError("pytest workflow reference invalid")

    # A workflow_run-triggered REA executes from the trusted default branch.
    # Its Actions run head_sha identifies that workflow context, not the PR
    # candidate; the SHA-bound receipt is the authoritative scanned target.
    _check_run(
        rea_run, run_id=rea_run_id, workflow_path=REA_WORKFLOW,
        conclusion="success",
    )
    rea_event = rea_run.get("event")
    if rea_event == "workflow_run":
        if rea_run.get("head_branch") != "main":
            raise ValueError("REA workflow_run is not from the trusted default branch")
    elif rea_event == "pull_request":
        # Accept only an exact same-repository PR head targeting main. The
        # receipt below independently binds the deterministic scan to repair_sha.
        pull_requests = rea_run.get("pull_requests")
        if (
            rea_run.get("head_sha") != repair_sha
            or not isinstance(pull_requests, list)
            or len(pull_requests) != 1
        ):
            raise ValueError("REA pull_request run identity is invalid")
        pr = pull_requests[0]
        head = pr.get("head") if isinstance(pr, dict) else None
        base = pr.get("base") if isinstance(pr, dict) else None
        head_repo = head.get("repo") if isinstance(head, dict) else None
        base_repo = base.get("repo") if isinstance(base, dict) else None
        if (
            not isinstance(head, dict)
            or head.get("sha") != repair_sha
            or not isinstance(head_repo, dict)
            or head_repo.get("id") != REPOSITORY_ID
            or head_repo.get("name") != "line-bot"
            or not isinstance(base, dict)
            or base.get("ref") != "main"
            or not isinstance(base_repo, dict)
            or base_repo.get("id") != REPOSITORY_ID
            or base_repo.get("name") != "line-bot"
        ):
            raise ValueError("REA pull_request is not an exact same-repository main-targeted PR")
    else:
        raise ValueError("REA run is not a trusted workflow_run or exact same-repository pull_request")
    finding_count = rea_receipt.get("rea_finding_count")
    diff_digest = rea_receipt.get("rea_diff_sha256")
    if (
        rea_receipt.get("schema_version") != 2
        or type(rea_receipt.get("run_attempt")) is not int
        or rea_receipt.get("run_attempt") != rea_run.get("run_attempt")
        or rea_receipt.get("run_id") != rea_run_id
        or rea_receipt.get("verified_sha") != repair_sha
        or not SHA_RE.fullmatch(rea_receipt.get("base_sha", ""))
        or rea_receipt.get("test_outcome") != "SUCCESS"
        or rea_receipt.get("identity_outcome") != "SUCCESS"
        or rea_receipt.get("risk") not in {"LOW", "MEDIUM"}
        or type(finding_count) is not int or finding_count < 0
        or not isinstance(diff_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", diff_digest)
    ):
        raise ValueError("REA receipt provenance or outcome invalid")

    for receipt in (pytest_receipt, rea_receipt):
        for authority in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "recovery_ai_resume_authorized", "merge_deploy_authorized",
        ):
            if receipt.get(authority, False) is not False:
                raise ValueError("evidence receipt contains forbidden authority")

    return {
        "status": "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW",
        "task_id": task_id,
        "failure_fingerprint": fingerprint,
        "repair_sha": repair_sha,
        "failure_run_id": failure_run_id,
        "pytest_run_id": pytest_run_id,
        "rea_run_id": rea_run_id,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }


def _read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError("failure result artifact unreadable") from exc
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("failure result artifact contains invalid JSONL") from exc
        if not isinstance(value, dict):
            raise ValueError("failure result artifact record must be an object")
        records.append(value)
    if not records:
        raise ValueError("failure result artifact is empty")
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--repair-sha", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--pytest-run-id", required=True, type=int)
    parser.add_argument("--rea-run-id", required=True, type=int)
    parser.add_argument("--confirm-cause-fixed", action="store_true")
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--failure-run-file", required=True)
    parser.add_argument("--failure-log-file", required=True)
    parser.add_argument("--failure-results-jsonl", required=True)
    parser.add_argument("--failure-catalog-file")
    parser.add_argument("--pytest-run-file", required=True)
    parser.add_argument("--pytest-receipt-file", required=True)
    parser.add_argument("--rea-run-file", required=True)
    parser.add_argument("--rea-receipt-file", required=True)
    parser.add_argument("--evidence-output", required=True)
    args = parser.parse_args()

    try:
        result = validate_resume_evidence(
            task_id=args.task_id,
            repair_sha=args.repair_sha,
            failure_run_id=args.failure_run_id,
            pytest_run_id=args.pytest_run_id,
            rea_run_id=args.rea_run_id,
            confirm_cause_fixed=args.confirm_cause_fixed,
            durable_state=_read_json(args.state_file),
            failure_run=_read_json(args.failure_run_file),
            failure_log=Path(args.failure_log_file).read_text(encoding="utf-8"),
            failure_results=_read_jsonl(args.failure_results_jsonl),
            failure_catalog=_read_json(args.failure_catalog_file) if args.failure_catalog_file else None,
            pytest_run=_read_json(args.pytest_run_file),
            pytest_receipt=_read_json(args.pytest_receipt_file),
            rea_run=_read_json(args.rea_run_file),
            rea_receipt=_read_json(args.rea_receipt_file),
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Recovery resume evidence blocked: {type(exc).__name__}: {exc}")
        return 1
    output_path = Path(args.evidence_output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
