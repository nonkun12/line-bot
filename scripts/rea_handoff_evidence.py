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
    """Validate the single source task row and return its nonce."""
    if not isinstance(row, dict):
        raise ValueError("candidate_evidence_row_invalid")
    task_id = row.get("task_id")
    nonce = row.get("run_nonce")
    if (
        not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id)
        or row.get("base_sha") != expected_base_sha
        or row.get("produced_sha") != expected_target_sha
        or not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce)
        or row.get("failure_reason") != "rea_artifact_hold"
        or not isinstance(row.get("rea_artifact"), dict)
        or row["rea_artifact"].get("reason_code") != "verification_incomplete"
    ):
        raise ValueError("candidate_evidence_identity_invalid")
    return nonce
