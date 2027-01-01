"""Fail-closed root-cause diagnosis contract for Recovery AI repair planning.

This module diagnoses only canonical, allowlisted failure evidence. It does not
invoke a model, execute commands, create patches, clear HOLD, or grant authority.
The returned plan is an input contract for the separately protected multi-lease
repair workflow; it is not evidence that a repair has run.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.loop_failure_codes import failure_code_category, is_safe_failure_code

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")
_TEST_ID = re.compile(r"^[A-Za-z0-9_./:-]{1,240}$")

# These are diagnosis labels, not executable recipes or patch instructions.
_ROOT_CAUSES = {
    "existing_test_missing": ("regression_test_removed", "tests/"),
    "required_regression_test_missing": ("regression_test_coverage_missing", "tests/"),
    "operational_validation_failure": ("operational_contract_regression", "scripts/"),
    "operational_validation_anchor_not_unique": ("ambiguous_validation_anchor", "scripts/"),
    "invalid_change_count": ("change_set_shape_invalid", "scripts/"),
    "invalid_change_count_repair_failed": ("change_set_shape_invalid", "scripts/"),
    "change_too_large": ("candidate_change_exceeds_bound", "scripts/"),
    "outside_allowed_paths": ("candidate_scope_violation", None),
    "protected_file": ("protected_path_touched", None),
    "existing_test_modified": ("protected_test_modified", None),
    "existing_test_modified_repair_failed": ("protected_test_modified", None),
    "sha_mismatch": ("source_identity_mismatch", None),
    "nonce_mismatch": ("worker_identity_mismatch", None),
}


class RecoveryDiagnosisError(ValueError):
    """Failure evidence cannot safely authorize a diagnosis plan."""


def build_root_cause_repair_plan(evidence: dict[str, Any]) -> dict[str, Any]:
    """Validate exact source evidence and return a bounded diagnosis/repair plan."""
    required = {
        "task_id", "source_run_id", "source_run_attempt", "source_sha",
        "failure_code", "failing_tests",
    }
    if not isinstance(evidence, dict) or set(evidence) != required:
        raise RecoveryDiagnosisError("failure_evidence_fields_invalid")
    task_id = evidence["task_id"]
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise RecoveryDiagnosisError("task_id_invalid")
    for key in ("source_run_id", "source_run_attempt"):
        if type(evidence[key]) is not int or evidence[key] <= 0:
            raise RecoveryDiagnosisError("source_run_identity_invalid")
    source_sha = evidence["source_sha"]
    if not isinstance(source_sha, str) or not _SHA40.fullmatch(source_sha):
        raise RecoveryDiagnosisError("source_sha_invalid")
    code = evidence["failure_code"]
    if not is_safe_failure_code(code):
        raise RecoveryDiagnosisError("failure_code_not_allowlisted")
    tests = evidence["failing_tests"]
    if not isinstance(tests, list) or len(tests) > 100 or any(
        not isinstance(item, str)
        or not _TEST_ID.fullmatch(item)
        or item.startswith("/")
        or "\\" in item
        or any(part in {".", ".."} for part in item.split("/"))
        for item in tests
    ):
        raise RecoveryDiagnosisError("failing_test_identifiers_invalid")

    category = failure_code_category(code)
    if category is None:
        raise RecoveryDiagnosisError("failure_category_unavailable")
    fingerprint_payload = {
        "task_id": task_id,
        "source_run_id": evidence["source_run_id"],
        "source_run_attempt": evidence["source_run_attempt"],
        "source_sha": source_sha,
        "failure_code": code,
        "failing_tests": sorted(set(tests)),
    }
    fingerprint = hashlib.sha256(json.dumps(
        fingerprint_payload, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()

    cause, scope = _ROOT_CAUSES.get(code, (None, None))
    repairable = category in {"invalid_task"} and cause is not None and scope is not None
    if category in {"security_violation", "invalid_evidence", "provider_error"}:
        disposition = "HOLD"
        reason = "security_or_evidence_failure_requires_human_review"
    elif category in {"network_transient", "service_unavailable", "rate_limited"}:
        disposition = "BOUNDED_RETRY_ONLY"
        reason = "transient_provider_failure_is_not_a_code_repair"
    elif repairable:
        disposition = "THREE_WORKER_REPAIR_REVIEW"
        reason = "allowlisted_root_cause_candidate"
    else:
        disposition = "HOLD"
        reason = "root_cause_not_in_allowlisted_diagnosis_catalog"

    return {
        "schema_version": 1,
        "status": "DIAGNOSIS_PLAN_READY" if repairable else "DIAGNOSIS_REQUIRES_GATE",
        "task_id": task_id,
        "source_run_id": evidence["source_run_id"],
        "source_run_attempt": evidence["source_run_attempt"],
        "source_sha": source_sha,
        "failure_code": code,
        "failure_category": category,
        "failure_fingerprint": fingerprint,
        "root_cause": cause,
        "allowed_repair_scope": scope,
        "disposition": disposition,
        "reason": reason,
        "required_worker_count": 3 if repairable else 0,
        "worker_roles": ["independent_diagnosis", "repair_candidate", "regression_verification"] if repairable else [],
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }


def build_single_worker_root_cause_repair_plan(evidence: dict[str, Any]) -> dict[str, Any]:
    """Return the same bounded diagnosis for the single-worker repair lane."""
    plan = build_root_cause_repair_plan(evidence)
    if plan.get("status") == "DIAGNOSIS_PLAN_READY":
        plan = {
            **plan,
            "disposition": "SINGLE_WORKER_REPAIR_REVIEW",
            "required_worker_count": 1,
            "worker_roles": ["single_worker_repair"],
        }
    return plan


__all__ = [
    "RecoveryDiagnosisError",
    "build_root_cause_repair_plan",
    "build_single_worker_root_cause_repair_plan",
]
