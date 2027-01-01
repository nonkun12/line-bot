"""Verify an exact run-local policy task before staging Recovery AI resume review.

This validates historical task identity only. It does not clear HOLD, authorize
execution, or mutate durable state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

REPOSITORY = "nonkun12/line-bot"
WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
OBSIDIAN_TASK_ID = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
TASK_ID_RE = re.compile(r"^(?:review-coverage-gap-[a-f0-9]{10}|review-agent-events-task-id-validation-20261229|obsidian-search-notes-invalid-utf8-boundary-20261230-r2|render-client-service-readiness-deadline-timeout-20261231)$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("runtime admission evidence is unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError("runtime admission evidence must be an object")
    return value


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SHA_RE.fullmatch(value):
        raise ValueError(f"{label} is invalid")
    return value


def verify_runtime_task_identity(
    *,
    task_id: str,
    failure_run_id: int,
    runtime_queue: dict[str, Any],
    runtime_catalog: dict[str, Any],
    runtime_catalog_bytes: bytes,
    admission: dict[str, Any],
    result_rows: list[dict[str, Any]],
    failure_run: dict[str, Any],
    failure_log: str,
    durable_state: dict[str, Any],
) -> dict[str, Any]:
    """Verify one exact failed task from either supported admission lane.

    Verification is read-only: a successful result carries no authority to clear
    HOLD or execute the task. The catalog-preapproved lane is distinct from the
    run-local policy lane and must prove its one-time, task-bound approval.
    """
    if not TASK_ID_RE.fullmatch(task_id):
        raise ValueError("runtime task ID is outside the admitted task class")
    if type(failure_run_id) is not int or failure_run_id < 1:
        raise ValueError("failure run ID is invalid")
    attempt = failure_run.get("run_attempt")
    if (failure_run.get("id") != failure_run_id
            or type(attempt) is not int or attempt < 1
            or failure_run.get("path") != WORKFLOW
            or failure_run.get("conclusion") != "failure"
            or not isinstance(failure_run.get("repository"), dict)
            or failure_run["repository"].get("full_name") != REPOSITORY):
        raise ValueError("failed workflow run identity or attempt mismatch")
    base_sha = _sha(failure_run.get("head_sha"), "failed run SHA")

    if (runtime_queue.get("version") != 1
            or runtime_queue.get("max_tasks_per_run") != 1
            or not isinstance(runtime_queue.get("tasks"), list)
            or len(runtime_queue["tasks"]) != 1):
        raise ValueError("runtime queue must contain exactly one admitted task")
    queue_task = runtime_queue["tasks"][0]
    if not isinstance(queue_task, dict) or queue_task.get("id") != task_id:
        raise ValueError("runtime queue task identity mismatch")

    catalog_tasks = runtime_catalog.get("tasks")
    if not isinstance(catalog_tasks, list):
        raise ValueError("runtime policy catalog is invalid")
    catalog_matches = [item for item in catalog_tasks
                       if isinstance(item, dict) and item.get("id") == task_id]
    if len(catalog_matches) != 1:
        raise ValueError("runtime policy catalog task must match exactly once")
    catalog_task = catalog_matches[0]
    if (catalog_task.get("execution_approved") is not True
            or catalog_task.get("instruction") != queue_task.get("instruction")
            or catalog_task.get("allowed_paths") != queue_task.get("allowed_paths")):
        raise ValueError("runtime queue differs from its admitted catalog identity")

    paths = queue_task.get("allowed_paths")
    instruction = queue_task.get("instruction")
    if (not isinstance(paths, list) or len(paths) != 1
            or not isinstance(paths[0], str)
            or not paths[0].startswith("tests/")
            or ".." in Path(paths[0]).parts
            or not isinstance(instruction, str) or not instruction.strip()):
        raise ValueError("runtime task scope is not one bounded test file")
    instruction_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    paths_digest = hashlib.sha256(
        json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    if len(result_rows) != 1:
        raise ValueError("failed run must contain exactly one task result")
    result = result_rows[0]
    approval = result.get("execution_approval")
    recovery = result.get("recovery_ai")
    decision = recovery.get("decision") if isinstance(recovery, dict) else None
    fingerprint = decision.get("fingerprint") if isinstance(decision, dict) else None

    if admission.get("status") == "POLICY_ADMITTED":
        catalog_digest = hashlib.sha256(runtime_catalog_bytes).hexdigest()
        obsidian_task = task_id == OBSIDIAN_TASK_ID
        render_client_task = task_id == "render-client-service-readiness-deadline-timeout-20261231"
        http_error_task = task_id == "review-coverage-gap-f421571328"
        if (admission.get("version") != 1
                or admission.get("policy_version") != "test-only-append-v1"
                or (not (obsidian_task or render_client_task or http_error_task) and admission.get("execution_scope") != "one_test_file_append_only")
                or (http_error_task and admission.get("execution_scope") not in {None, "one_test_file_append_only"})
                or admission.get("admitted_task_id") != task_id
                or admission.get("base_sha") != base_sha
                or admission.get("admitted_catalog_sha256") != catalog_digest
                or admission.get("admitted_allowed_path") != paths[0]
                or admission.get("persistent_catalog_modified") is not False
                or admission.get("durable_state_modified") is not False
                or admission.get("held_tasks_resumed") is not False):
            raise ValueError("policy admission receipt does not bind this run and catalog")
        if obsidian_task:
            if (paths != ["tests/test_obsidian.py"]
                    or not instruction.startswith(
                        "tests/test_obsidian.py のみに、新しい固有名の pytest 回帰テストを1件だけ追加してください。"
                    )
                    or admission.get("admitted_source_path") != "core/obsidian.py"
                    or admission.get("admitted_source_function") != "ObsidianVault.search_notes"
                    or admission.get("exact_task_dispatch") is not True
                    or admission.get("execution_approved") is not True
                    or type(admission.get("max_tasks")) is not int
                    or admission.get("max_tasks") != 1
                    or admission.get("local_model_provider") != "litert-lm"
                    or admission.get("local_model_name") != "gemma4-e2b"
                    or admission.get("local_model_inference_verified") is not True):
                raise ValueError("Obsidian runtime task scope or admission receipt is invalid")
            consumption = approval.get("consumption") if isinstance(approval, dict) else None
            rea = result.get("rea")
            tower = result.get("control_tower")
            orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
            legacy_failure_shape = (
                result.get("status") == "FAIL"
                and result.get("failure_code") == "invalid_change_count_repair_failed"
                and result.get("failure_reason") == "worker_execution_not_patch_ready"
                and isinstance(orchestration, dict)
                and orchestration.get("phase") == "HOLD"
                and orchestration.get("next_action") == "HOLD_FOR_REVIEW"
                and orchestration.get("reason_code") == "recovery_ai_requires_hold"
            )
            if legacy_failure_shape and (
                task_id not in failure_log
                or "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1" not in failure_log
            ):
                raise ValueError("failed run log does not identify the exact halted Obsidian task")
            legacy_failure = legacy_failure_shape
            goal_worker = result.get("goal_worker")
            postgen = result.get("post_generation_rea")
            rea_artifact = result.get("rea_artifact")
            independent = rea_artifact.get("independent_verification") if isinstance(rea_artifact, dict) else None
            recovery_independent = recovery.get("independent_verification") if isinstance(recovery, dict) else None
            tower_recorded = tower.get("recorded") if isinstance(tower, dict) else None
            recovery_recorded = recovery.get("recorded") if isinstance(recovery, dict) else None
            provisional_rea_hold = (
                result.get("status") == "BLOCKED"
                and result.get("exit_code") == 1
                and result.get("child_exit_code") == 84
                and result.get("failure_reason") == "rea_artifact_hold"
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
                and isinstance(goal_worker, dict)
                and goal_worker.get("base_sha") == base_sha
                and goal_worker.get("target_sha") == result.get("produced_sha")
                and goal_worker.get("changed_paths") == ["tests/test_obsidian.py"]
                and DIGEST_RE.fullmatch(str(goal_worker.get("patch_sha256", ""))) is not None
                and goal_worker.get("isolation") == "PASS"
                and goal_worker.get("stop_supervisor") == "PASS"
                and goal_worker.get("rea_gate") == "PASS"
                and goal_worker.get("execution_authorized") is False
                and goal_worker.get("patch_authorized") is False
                and goal_worker.get("merge_deploy_authorized") is False
                and isinstance(postgen, dict)
                and postgen.get("status") == "PASS"
                and postgen.get("base_sha") == base_sha
                and postgen.get("target_sha") == result.get("produced_sha")
                and postgen.get("diagnostic_only") is False
                and postgen.get("publish_gate_passed") is False
                and DIGEST_RE.fullmatch(str(postgen.get("diff_sha256", ""))) is not None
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
                and recovery_recorded is True
                and isinstance(recovery, dict)
                and recovery.get("status") == "BLOCKED"
                and tower_recorded is True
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
            if (result.get("task_id") != task_id
                    or result.get("base_sha") != base_sha
                    or result.get("instruction_sha256") != instruction_digest
                    or result.get("allowed_paths_sha256") != paths_digest
                    or not isinstance(approval, dict)
                    or approval.get("gate") != "PASS"
                    or approval.get("scope") != "run_local_test_policy"
                    or approval.get("actor") != f"policy-admission-run-{failure_run_id}"
                    or approval.get("reason_code") != "run_local_test_policy_admission"
                    or approval.get("task_id") != task_id
                    or approval.get("instruction_sha256") != instruction_digest
                    or approval.get("allowed_paths_sha256") != paths_digest
                    or approval.get("base_sha") != base_sha
                    or approval.get("execution_authorized") is not True
                    or not isinstance(consumption, dict)
                    or consumption.get("gate") != "PASS"
                    or consumption.get("reason_code") != "approval_consumed_once"
                    or not isinstance(consumption.get("marker_ref"), str)
                    or not consumption["marker_ref"].startswith("refs/heads/rsi-approval-consumed/")
                    or consumption.get("marker_sha") != base_sha
                    or not isinstance(decision, dict)
                    or decision.get("action") != "HOLD"
                    or decision.get("reason") != "non_repairable_failure"
                    or decision.get("task_id") != task_id
                    or not isinstance(rea, dict)
                    or rea.get("gate") != "PASS"
                    or rea.get("mode") != "OBSERVE_ONLY"
                    or rea.get("target_sha") != base_sha
                    or rea.get("scanner_status") != "PASS"
                    or rea.get("finding_count") != 0
                    or rea.get("execution_authorized") is not False
                    or rea.get("patch_authorized") is not False
                    or rea.get("hold_clear_authorized") is not False
                    or rea.get("merge_deploy_authorized") is not False
                    or not (legacy_failure or provisional_rea_hold)):
                raise ValueError("Obsidian failed task evidence does not bind the exact held task")
            if legacy_failure:
                expected_category = "invalid_task"
            else:
                expected_category = "invalid_evidence"
            expected_reason = "non_repairable_failure"
            policy_version = "test-only-append-v1"
        elif http_error_task:
            expected_instruction_prefix = (
                "tests/test_universal_app_builder.py のみに新しい固有名の回帰テストを1件追加してください。"
                "scripts/universal_app_builder.py の github_api が urllib.error.HTTPError を受けたとき、"
            )
            if (paths != ["tests/test_universal_app_builder.py"]
                    or not instruction.startswith(expected_instruction_prefix)
                    or admission.get("admitted_source_path") != "scripts/universal_app_builder.py"
                    or admission.get("admitted_source_function") != "github_api"
                    or admission.get("exact_task_dispatch") is not True
                    or admission.get("execution_approved") is not True
                    or type(admission.get("max_tasks")) is not int
                    or admission.get("max_tasks") != 1
                    or admission.get("local_model_provider") != "litert-lm"
                    or admission.get("local_model_name") != "gemma4-e2b"
                    or admission.get("local_model_inference_verified") is not True):
                raise ValueError("HTTPError runtime task scope or admission receipt is invalid")
            consumption = approval.get("consumption") if isinstance(approval, dict) else None
            goal_worker = result.get("goal_worker")
            postgen = result.get("post_generation_rea")
            rea_artifact = result.get("rea_artifact")
            artifact_independent = (
                rea_artifact.get("independent_verification")
                if isinstance(rea_artifact, dict) else None
            )
            recovery_independent = (
                recovery.get("independent_verification")
                if isinstance(recovery, dict) else None
            )
            tower = result.get("control_tower")
            orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
            produced_sha = result.get("produced_sha")
            if (result.get("task_id") != task_id
                    or result.get("status") != "BLOCKED"
                    or result.get("exit_code") != 1
                    or result.get("child_exit_code") != 84
                    or result.get("failure_reason") != "rea_artifact_hold"
                    or result.get("base_sha") != base_sha
                    or not isinstance(produced_sha, str)
                    or not SHA_RE.fullmatch(produced_sha)
                    or result.get("provisional") is not True
                    or result.get("finalization_state") != "FINALIZED_PENDING_REVIEW"
                    or result.get("finalization_failure_reason") is not None
                    or result.get("task_completed") is not False
                    or result.get("review_state") != "HUMAN_REVIEW_REQUIRED"
                    or not isinstance(goal_worker, dict)
                    or goal_worker.get("base_sha") != base_sha
                    or goal_worker.get("target_sha") != produced_sha
                    or goal_worker.get("changed_paths") != ["tests/test_universal_app_builder.py"]
                    or DIGEST_RE.fullmatch(str(goal_worker.get("patch_sha256", ""))) is None
                    or goal_worker.get("isolation") != "PASS"
                    or goal_worker.get("stop_supervisor") != "PASS"
                    or goal_worker.get("rea_gate") != "PASS"
                    or goal_worker.get("execution_authorized") is not False
                    or goal_worker.get("patch_authorized") is not False
                    or goal_worker.get("merge_deploy_authorized") is not False
                    or not isinstance(postgen, dict)
                    or postgen.get("status") != "PASS"
                    or postgen.get("base_sha") != base_sha
                    or postgen.get("target_sha") != produced_sha
                    or postgen.get("diagnostic_only") is not False
                    or postgen.get("publish_gate_passed") is not False
                    or DIGEST_RE.fullmatch(str(postgen.get("diff_sha256", ""))) is None
                    or not isinstance(rea_artifact, dict)
                    or rea_artifact.get("status") != "HOLD"
                    or rea_artifact.get("reason_code") != "verification_incomplete"
                    or rea_artifact.get("tests") != "UNKNOWN"
                    or rea_artifact.get("risk") != "MEDIUM"
                    or rea_artifact.get("diff_scan") != "PASS"
                    or rea_artifact.get("stop_state") != "INACTIVE"
                    or rea_artifact.get("hold_state") != "CLEAR"
                    or rea_artifact.get("changed_file_count") != 1
                    or any(rea_artifact.get(key) is not False for key in (
                        "execution_authorized", "patch_authorized",
                        "hold_clear_authorized", "merge_deploy_authorized"
                    ))
                    or not isinstance(artifact_independent, dict)
                    or artifact_independent.get("reason_code") != "trusted_run_metadata_missing"
                    or artifact_independent.get("verification_run_id") is not None
                    or artifact_independent.get("verified_sha") is not None
                    or not isinstance(recovery_independent, dict)
                    or recovery_independent.get("status") != "VERIFIED_PENDING_REVIEW"
                    or recovery_independent.get("candidate_branch") != f"rea-candidate/{failure_run_id}"
                    or recovery_independent.get("candidate_sha") != produced_sha
                    or type(recovery_independent.get("verification_run_id")) is not int
                    or recovery_independent.get("verification_run_id") < 1
                    or any(recovery_independent.get(key) is not False for key in (
                        "execution_authorized", "patch_authorized", "hold_clear_authorized",
                        "merge_deploy_authorized", "recovery_ai_resume_authorized"
                    ))
                    or not isinstance(recovery, dict)
                    or recovery.get("recorded") is not True
                    or recovery.get("status") != "BLOCKED"
                    or not isinstance(decision, dict)
                    or decision.get("action") != "HOLD"
                    or decision.get("reason") != "non_repairable_failure"
                    or decision.get("task_id") != task_id
                    or decision.get("requires_human") is not True
                    or not isinstance(tower, dict)
                    or tower.get("recorded") is not True
                    or not isinstance(orchestration, dict)
                    or orchestration.get("phase") != "BLOCKED"
                    or orchestration.get("next_action") != "REPORT_BLOCKED"
                    or orchestration.get("reason_code") != "external_prerequisite_missing"
                    or orchestration.get("allow_continue") is not False
                    or orchestration.get("repair_executed") is not False
                    or f"REA_CANDIDATE=PUBLISHED branch=rea-candidate/{failure_run_id} sha={produced_sha}" not in failure_log
                    or "REA_INDEPENDENT_VERIFICATION=DISPATCHED" not in failure_log
                    or "REA_VERIFICATION_RECONCILIATION=VERIFIED_PENDING_REVIEW" not in failure_log
                    or "REA_VERIFICATION_REASON=exact_sha_verification_passed_review_required" not in failure_log
                    or not (
                        "AUTONOMOUS_TEST_POSTRUN_BLOCKED: new_test_must_not_add_imports" in failure_log
                        or (
                            "REA_TASK_FINALIZATION=VERIFIED_PENDING_REVIEW" in failure_log
                            and "REA_TASK_FINALIZATION_REASON=independent_verification_passed_human_review_required" in failure_log
                        )
                    )):
                raise ValueError("HTTPError failed task evidence does not bind the exact held task")
            if (not isinstance(approval, dict)
                    or approval.get("gate") != "PASS"
                    or approval.get("scope") != "run_local_test_policy"
                    or approval.get("actor") != f"policy-admission-run-{failure_run_id}"
                    or approval.get("reason_code") != "run_local_test_policy_admission"
                    or approval.get("task_id") != task_id
                    or approval.get("instruction_sha256") != instruction_digest
                    or approval.get("allowed_paths_sha256") != paths_digest
                    or approval.get("base_sha") != base_sha
                    or approval.get("execution_authorized") is not True
                    or not isinstance(consumption, dict)
                    or consumption.get("gate") != "PASS"
                    or consumption.get("reason_code") != "approval_consumed_once"
                    or not isinstance(consumption.get("marker_ref"), str)
                    or not consumption["marker_ref"].startswith("refs/heads/rsi-approval-consumed/")
                    or consumption.get("marker_sha") != base_sha
                    or not isinstance(rea := result.get("rea"), dict)
                    or rea.get("gate") != "PASS"
                    or rea.get("mode") != "OBSERVE_ONLY"
                    or rea.get("target_sha") != base_sha
                    or rea.get("scanner_status") != "PASS"
                    or rea.get("finding_count") != 0
                    or rea.get("execution_authorized") is not False
                    or rea.get("patch_authorized") is not False
                    or rea.get("hold_clear_authorized") is not False
                    or rea.get("merge_deploy_authorized") is not False):
                raise ValueError("HTTPError failed task evidence does not bind the exact held task")
            expected_category = "invalid_evidence"
            expected_reason = "non_repairable_failure"
            policy_version = "test-only-append-v1"
        elif render_client_task:
            if (paths != ["tests/test_render_client.py"]
                    or not instruction.startswith(
                        "tests/test_render_client.py のみに、新しい固有名の pytest 回帰テストを1件だけ末尾に追加してください。対象実装は render_client.wait_for_service_running です。"
                    )
                    or admission.get("admitted_source_path") != "render_client.py"
                    or admission.get("admitted_source_function") != "wait_for_service_running"
                    or admission.get("exact_task_dispatch") is not True
                    or admission.get("execution_approved") is not True
                    or type(admission.get("max_tasks")) is not int
                    or admission.get("max_tasks") != 1
                    or admission.get("local_model_provider") != "litert-lm"
                    or admission.get("local_model_name") != "gemma4-e2b"
                    or admission.get("local_model_inference_verified") is not True):
                raise ValueError("Render client runtime task scope or admission receipt is invalid")
            consumption = approval.get("consumption") if isinstance(approval, dict) else None
            failure_evidence = result.get("failure_evidence")
            rea = result.get("rea")
            tower = result.get("control_tower")
            orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
            if (result.get("task_id") != task_id
                    or result.get("status") != "FAIL"
                    or result.get("exit_code") != 1
                    or result.get("child_exit_code") != 1
                    or result.get("failure_reason") != "worker_execution_not_patch_ready"
                    or result.get("produced_sha") != base_sha
                    or not isinstance(failure_evidence, dict)
                    or failure_evidence.get("reason_code") != "worker_execution_not_patch_ready"
                    or failure_evidence.get("exception_class") != "WorkerSandboxError"
                    or failure_evidence.get("raw_output_included") is not False
                    or not isinstance(approval, dict)
                    or approval.get("gate") != "PASS"
                    or approval.get("scope") != "run_local_test_policy"
                    or approval.get("actor") != f"policy-admission-run-{failure_run_id}"
                    or approval.get("reason_code") != "run_local_test_policy_admission"
                    or approval.get("task_id") != task_id
                    or approval.get("instruction_sha256") != instruction_digest
                    or approval.get("allowed_paths_sha256") != paths_digest
                    or approval.get("base_sha") != base_sha
                    or approval.get("execution_authorized") is not True
                    or not isinstance(consumption, dict)
                    or consumption.get("gate") != "PASS"
                    or consumption.get("reason_code") != "approval_consumed_once"
                    or not isinstance(consumption.get("marker_ref"), str)
                    or not consumption["marker_ref"].startswith("refs/heads/rsi-approval-consumed/")
                    or consumption.get("marker_sha") != base_sha
                    or not isinstance(decision, dict)
                    or decision.get("action") != "HOLD"
                    or decision.get("reason") != "repair_budget_exhausted"
                    or decision.get("task_id") != task_id
                    or not isinstance(rea, dict)
                    or rea.get("gate") != "PASS"
                    or rea.get("mode") != "OBSERVE_ONLY"
                    or rea.get("target_sha") != base_sha
                    or rea.get("scanner_status") != "PASS"
                    or rea.get("finding_count") != 0
                    or rea.get("execution_authorized") is not False
                    or rea.get("patch_authorized") is not False
                    or rea.get("hold_clear_authorized") is not False
                    or rea.get("merge_deploy_authorized") is not False
                    or not isinstance(tower, dict)
                    or tower.get("recorded") is not True
                    or not isinstance(orchestration, dict)
                    or orchestration.get("phase") != "HOLD"
                    or orchestration.get("next_action") != "HOLD_FOR_REVIEW"
                    or orchestration.get("reason_code") != "recovery_ai_requires_hold"
                    or orchestration.get("allow_continue") is not False
                    or orchestration.get("task_id") != task_id
                    or orchestration.get("repair_executed") is not False):
                raise ValueError("Render client failed task evidence does not bind the exact held task")
            expected_category = "unknown"
            expected_reason = "repair_budget_exhausted"
            policy_version = "test-only-append-v1"
            if "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1" not in failure_log:
                raise ValueError("failed run log does not identify the exact Render client task failure")
        else:
            if (paths != ["tests/test_line_development_worker_v2.py"]
                    or not instruction.startswith(
                        "自律ポリシー test-only-append-v1 による限定テストタスクです。"
                    )):
                raise ValueError("runtime task path scope is not the exact admitted test file")
            if (result.get("status") != "FAIL"
                    or result.get("failure_code") != "invalid_task"
                    or result.get("base_sha") != base_sha
                    or result.get("instruction_sha256") != instruction_digest
                    or result.get("allowed_paths_sha256") != paths_digest
                    or not isinstance(approval, dict)
                    or approval.get("gate") != "PASS"
                    or approval.get("scope") != "run_local_test_policy"
                    or approval.get("actor") != "policy-admission"
                    or approval.get("task_id") != task_id
                    or approval.get("instruction_sha256") != instruction_digest
                    or approval.get("allowed_paths_sha256") != paths_digest
                    or approval.get("base_sha") != base_sha
                    or approval.get("execution_authorized") is not True
                    or not isinstance(decision, dict)
                    or decision.get("action") != "HOLD"
                    or decision.get("reason") != "non_repairable_failure"
                    or decision.get("task_id") != task_id):
                raise ValueError("failed task result does not bind the admitted task identity")
            expected_category = "invalid_task"
            expected_reason = "non_repairable_failure"
            policy_version = "test-only-append-v1"
            if f"MINIMAL_LOOP:HALT task={task_id}" not in failure_log:
                raise ValueError("failed run log does not identify the exact halted task")

    elif admission.get("status") == "POLICY_SKIPPED":
        # Existing reviewed catalog work has priority over the optional
        # run-local policy lane. A skip is acceptable only when it explicitly
        # preserves the pre-existing one-task queue without mutating state.
        common_skip_receipt = (
            type(admission.get("version")) is int
            and admission.get("version") == 1
            and admission.get("persistent_catalog_modified") is False
            and admission.get("durable_state_modified") is False
            and admission.get("held_tasks_resumed") is False
        )
        legacy_priority_skip = (
            admission.get("reason") == "existing_approved_queue_has_priority"
            and admission.get("execution_queue_cleared") is False
            and admission.get("admitted_task_id") is None
            and type(admission.get("max_tasks_per_cycle")) is int
            and admission.get("max_tasks_per_cycle") == 1
        )
        analyzer_missing_skip = (
            admission.get("reason") == "analyzer_did_not_report_reviewable_candidates"
            and admission.get("status") == "POLICY_SKIPPED"
            and admission.get("policy_version") == "test-only-append-v1"
            and admission.get("admitted_task_id") is None
            and type(admission.get("max_tasks_per_cycle")) is int
            and admission.get("max_tasks_per_cycle") == 1
            and admission.get("execution_queue_cleared") is False
            and admission.get("execution_scope") == "one_test_file_append_only"
            and set(admission) == {
                "version", "policy_version", "status", "reason", "admitted_task_id",
                "max_tasks_per_cycle", "persistent_catalog_modified",
                "durable_state_modified", "held_tasks_resumed",
                "execution_queue_cleared", "execution_scope",
            }
        )
        legacy_analyzer_report_missing_skip = (
            admission.get("reason") == "analyzer_report_missing"
            and admission.get("status") == "POLICY_SKIPPED"
            and admission.get("policy_version") == "test-only-append-v1"
            and set(admission) == {
                "version", "policy_version", "status", "reason",
                "persistent_catalog_modified", "durable_state_modified",
                "held_tasks_resumed",
            }
        )
        if not common_skip_receipt or not (
            legacy_priority_skip or analyzer_missing_skip or legacy_analyzer_report_missing_skip
        ):
            raise ValueError("catalog preapproval skip receipt is invalid")
        consumption = approval.get("consumption") if isinstance(approval, dict) else None
        rea = result.get("rea")
        tower = result.get("control_tower")
        orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
        authenticated_dispatch = (
            approval.get("scope") == "execution"
            and approval.get("actor") == "nonkun12"
            and approval.get("reason_code") == "authenticated_workflow_dispatch_approval"
        ) if isinstance(approval, dict) else False
        catalog_preapproval = (
            approval.get("scope") == "catalog_preapproved_execution"
            and approval.get("actor") == "catalog-preapproved"
        ) if isinstance(approval, dict) else False
        if (result.get("status") != "FAIL"
                or result.get("base_sha") != base_sha
                or result.get("instruction_sha256") != instruction_digest
                or result.get("allowed_paths_sha256") != paths_digest
                or not isinstance(approval, dict)
                or approval.get("gate") != "PASS"
                or not (catalog_preapproval or authenticated_dispatch)
                or approval.get("task_id") != task_id
                or approval.get("instruction_sha256") != instruction_digest
                or approval.get("allowed_paths_sha256") != paths_digest
                or approval.get("base_sha") != base_sha
                or approval.get("execution_authorized") is not True
                or not isinstance(consumption, dict)
                or consumption.get("gate") != "PASS"
                or consumption.get("reason_code") != "approval_consumed_once"
                or not isinstance(consumption.get("marker_ref"), str)
                or not consumption["marker_ref"].startswith("refs/heads/rsi-approval-consumed/")
                or consumption.get("marker_sha") != base_sha
                or not isinstance(decision, dict)
                or decision.get("action") != "HOLD"
                or decision.get("task_id") != task_id
                or not isinstance(rea, dict)
                or rea.get("gate") != "PASS"
                or rea.get("mode") != "OBSERVE_ONLY"
                or rea.get("target_sha") != base_sha
                or rea.get("scanner_status") != "PASS"
                or rea.get("finding_count") != 0
                or rea.get("execution_authorized") is not False
                or rea.get("patch_authorized") is not False
                or rea.get("hold_clear_authorized") is not False
                or rea.get("merge_deploy_authorized") is not False
                or not isinstance(orchestration, dict)
                or orchestration.get("phase") != "HOLD"
                or orchestration.get("next_action") != "HOLD_FOR_REVIEW"
                or orchestration.get("reason_code") != "recovery_ai_requires_hold"
                or orchestration.get("allow_continue") is not False
                or orchestration.get("repair_executed") is not False):
            raise ValueError("catalog-preapproved failed task evidence does not bind the exact task")
        if catalog_preapproval:
            if (result.get("failure_reason") != "task_runtime_failed"
                    or decision.get("reason") != "repair_budget_exhausted"):
                raise ValueError("catalog-preapproved failed task evidence does not bind the exact task")
            expected_category = "unknown"
            expected_reason = "repair_budget_exhausted"
            policy_version = "catalog-preapproved"
        else:
            if (result.get("failure_reason") != "goal_worker_candidate_evidence_invalid"
                    or result.get("failure_code") != "invalid_failure_code_evidence"
                    or decision.get("reason") != "non_repairable_failure"):
                raise ValueError("authenticated dispatch failure evidence does not bind the exact task")
            expected_category = "invalid_evidence"
            expected_reason = "non_repairable_failure"
            policy_version = "authenticated-workflow-dispatch"
        if "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit" not in failure_log:
            raise ValueError("failed run log does not identify the catalog task runtime failure")
    else:
        raise ValueError("unsupported runtime task admission lane")

    if not isinstance(fingerprint, str) or not DIGEST_RE.fullmatch(fingerprint):
        raise ValueError("failed task result has an invalid Recovery AI fingerprint")
    recovery_state = durable_state.get("recovery_ai")
    records = recovery_state.get("tasks") if isinstance(recovery_state, dict) else None
    record = records.get(task_id) if isinstance(records, dict) else None
    if (not isinstance(record, dict)
            or record.get("held") is not True
            or record.get("last_category") != expected_category
            or record.get("last_decision_action") != "HOLD"
            or record.get("last_decision_reason") != expected_reason
            or record.get("last_fingerprint") != fingerprint):
        raise ValueError("durable Recovery AI HOLD does not match failed-run fingerprint")

    return {
        "status": "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY",
        "task_id": task_id,
        "failure_run_id": failure_run_id,
        "base_sha": base_sha,
        "policy_version": policy_version,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
        "failure_fingerprint": fingerprint,
        "hold_preserved": True,
        "execution_authorized": False,
        "hold_clear_authorized": False,
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--runtime-queue", required=True)
    parser.add_argument("--runtime-catalog", required=True)
    parser.add_argument("--admission", required=True)
    parser.add_argument("--results-jsonl", required=True)
    parser.add_argument("--failure-run", required=True)
    parser.add_argument("--failure-log", required=True)
    parser.add_argument("--durable-state", required=True)
    args = parser.parse_args()
    try:
        catalog_path = Path(args.runtime_catalog)
        catalog_bytes = catalog_path.read_bytes()
        rows = []
        for line in Path(args.results_jsonl).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("task result row must be an object")
                rows.append(row)
        result = verify_runtime_task_identity(
            task_id=args.task_id,
            failure_run_id=args.failure_run_id,
            runtime_queue=_json(args.runtime_queue),
            runtime_catalog=_json(catalog_path),
            runtime_catalog_bytes=catalog_bytes,
            admission=_json(args.admission),
            result_rows=rows,
            failure_run=_json(args.failure_run),
            failure_log=Path(args.failure_log).read_text(encoding="utf-8"),
            durable_state=_json(args.durable_state),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"Runtime task resume evidence blocked: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
