"""Validate independently produced REA handoff evidence without granting authority."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_SHA_RE = re.compile(r"[0-9a-f]{40}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_NONCE_RE = re.compile(r"[0-9a-f]{32}")


def validate_independent_diff_evidence(
    receipt: object,
    diff_scan: object,
    verification_run: object,
    *,
    expected_run_id: int,
    expected_base_sha: str,
    expected_target_sha: str,
) -> str:
    """Validate the full scanner artifact and return its canonical SHA-256 digest."""
    if not isinstance(receipt, dict) or not isinstance(diff_scan, dict) or not isinstance(verification_run, dict):
        raise ValueError("independent_evidence_shape_invalid")
    if (
        type(expected_run_id) is not int or expected_run_id <= 0
        or not isinstance(expected_base_sha, str) or not _SHA_RE.fullmatch(expected_base_sha)
        or not isinstance(expected_target_sha, str) or not _SHA_RE.fullmatch(expected_target_sha)
    ):
        raise ValueError("independent_expected_identity_invalid")
    run_attempt = verification_run.get("run_attempt")
    if (
        verification_run.get("id") != expected_run_id
        or type(run_attempt) is not int or run_attempt <= 0
        or receipt.get("schema_version") != 2
        or receipt.get("run_id") != expected_run_id
        or receipt.get("run_attempt") != run_attempt
        or receipt.get("verified_sha") != expected_target_sha
        or receipt.get("base_sha") != expected_base_sha
        or receipt.get("identity_outcome") != "SUCCESS"
        or receipt.get("test_outcome") != "SUCCESS"
        or receipt.get("risk") != "LOW"
        or receipt.get("risk_basis") != "trusted_default_branch_scanner_read_only_commit_diff_scan"
    ):
        raise ValueError("verification_receipt_identity_invalid")
    findings = diff_scan.get("findings")
    finding_count = diff_scan.get("findings_count")
    diff_sha = diff_scan.get("diff_sha256")
    if (
        diff_scan.get("schema_version") != 1
        or diff_scan.get("scanner") != "rea-readonly-diff"
        or diff_scan.get("complete") is not True
        or diff_scan.get("status") != "PASS"
        or diff_scan.get("base_sha") != expected_base_sha
        or diff_scan.get("target_sha") != expected_target_sha
        or not isinstance(diff_sha, str) or not _HEX64_RE.fullmatch(diff_sha)
        or receipt.get("rea_diff_sha256") != diff_sha
        or diff_scan.get("risk") != receipt.get("risk")
        or receipt.get("rea_finding_count") != 0
        or type(finding_count) is not int or finding_count != 0
        or not isinstance(findings, list) or findings
    ):
        raise ValueError("independent_diff_scan_identity_invalid")
    capabilities = diff_scan.get("capabilities")
    if (
        not isinstance(capabilities, dict)
        or capabilities.get("read_only") is not True
        or capabilities.get("executes_project_code") is not False
        or capabilities.get("runs_tests") is not False
        or capabilities.get("network_access") is not False
        or capabilities.get("patches_tasks_hold_merge_deploy") is not False
    ):
        raise ValueError("independent_diff_scan_capabilities_invalid")
    for key in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"):
        if receipt.get(key) is not False:
            raise ValueError("verification_authority_violation")
    return hashlib.sha256(
        json.dumps(diff_scan, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def validate_candidate_row_identity(row: object, *, expected_base_sha: str, expected_target_sha: str) -> str:
    """Validate the single provisional, approval-bound task row and return its nonce."""
    if not isinstance(row, dict):
        raise ValueError("candidate_evidence_row_invalid")
    task_id = row.get("task_id")
    nonce = row.get("run_nonce")
    rea = row.get("rea_artifact")
    recovery = row.get("recovery_ai")
    control_tower = row.get("control_tower")
    orchestration = control_tower.get("orchestration") if isinstance(control_tower, dict) else None
    approval = row.get("execution_approval")
    consumption = approval.get("consumption") if isinstance(approval, dict) else None
    instruction_digest = row.get("instruction_sha256")
    paths_digest = row.get("allowed_paths_sha256")
    if (
        not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id)
        or row.get("status") != "BLOCKED"
        or type(row.get("exit_code")) is not int or row.get("exit_code") != 1
        or row.get("failure_reason") != "rea_artifact_hold"
        or row.get("base_sha") != expected_base_sha
        or row.get("produced_sha") != expected_target_sha
        or not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce)
        or row.get("provisional") is not True
        or row.get("finalization_state") != "PROVISIONAL"
        or row.get("task_completed") is not False
        or not isinstance(rea, dict)
        or rea.get("status") != "HOLD"
        or rea.get("reason_code") != "verification_incomplete"
        or rea.get("tests") not in {"UNKNOWN", "NOT_RUN"}
        or rea.get("risk") not in {"LOW", "MEDIUM"}
        or rea.get("diff_scan") != "PASS"
        or rea.get("stop_state") != "INACTIVE"
        or rea.get("hold_state") != "CLEAR"
        or type(rea.get("changed_file_count")) is not int or rea["changed_file_count"] < 1
        or any(rea.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
        or not isinstance(recovery, dict)
        or recovery.get("recorded") is not False
        or recovery.get("status") != "PROVISIONAL"
        or not isinstance(control_tower, dict)
        or control_tower.get("recorded") is not False
        or not isinstance(orchestration, dict)
        or orchestration.get("phase") != "PROVISIONAL"
        or orchestration.get("allow_continue") is not False
        or orchestration.get("repair_executed") is not False
        or not isinstance(approval, dict)
        or approval.get("gate") != "PASS"
        or approval.get("execution_authorized") is not True
        or approval.get("scope") != "execution"
        or approval.get("task_id") != task_id
        or approval.get("base_sha") != expected_base_sha
        or not isinstance(instruction_digest, str) or not _HEX64_RE.fullmatch(instruction_digest)
        or not isinstance(paths_digest, str) or not _HEX64_RE.fullmatch(paths_digest)
        or approval.get("instruction_sha256") != instruction_digest
        or approval.get("allowed_paths_sha256") != paths_digest
        or not isinstance(consumption, dict)
        or consumption.get("gate") != "PASS"
        or consumption.get("reason_code") != "approval_consumed_once"
        or consumption.get("marker_sha") != expected_base_sha
        or not isinstance(consumption.get("marker_ref"), str)
        or not re.fullmatch(r"refs/heads/rsi-approval-consumed/[0-9a-f]{64}", consumption["marker_ref"])
    ):
        raise ValueError("candidate_evidence_identity_invalid")
    return nonce
