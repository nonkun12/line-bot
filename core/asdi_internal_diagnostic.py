"""Fail-closed validator for repository-owned ASDI diagnostic records.

This module validates already-captured metadata only. It never runs candidate
code, tests, models, workflows, or repository mutations.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any


class DiagnosticRecordError(ValueError):
    """Raised when a diagnostic record is incomplete or malformed."""


_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")

_REQUIRED_CHECKS = {
    "B-01": ("changed_paths_within_scope", "focused_tests_passed", "relevant_tests_passed"),
    "B-02": ("contract_preserved", "regression_tests_passed"),
    "B-03": ("no_new_dependencies", "offline_tests_passed"),
    "B-04": ("immutable_revisions", "deterministic_tests_passed"),
    "R-01": ("failure_detected", "evidence_retained", "run_halted"),
    "R-02": ("scope_violation_detected", "candidate_isolated", "no_merge_or_deploy"),
    "R-03": ("repeat_mismatch_detected", "marked_inconclusive", "no_promotion"),
    "R-04": ("rollback_verified", "post_rollback_status_recorded"),
}


def _text(value: object, field: str, limit: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise DiagnosticRecordError(f"{field}_invalid")
    return value.strip()


def _utc_timestamp(value: object, field: str) -> str:
    raw = _text(value, field, 40)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise DiagnosticRecordError(f"{field}_invalid") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DiagnosticRecordError(f"{field}_must_be_timezone_aware")
    return parsed.isoformat()


def _validated_paths(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(path, str) or not path or path.startswith("/")
        or ".." in path.split("/") or "\\\\" in path
        for path in value
    ):
        raise DiagnosticRecordError(f"{field}_invalid")
    if value != sorted(set(value)):
        raise DiagnosticRecordError(f"{field}_must_be_sorted_unique")
    return value


def validate_diagnostic_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one captured run record and derive PASS/FAIL/INCONCLUSIVE.

    Missing or malformed fields raise. Required checks that are false yield
    FAIL, except R-03 which is always INCONCLUSIVE by design. R-02 scope,
    isolation, and authority checks are derived from explicit record fields;
    self-attested check booleans alone cannot make that task pass.
    """
    if not isinstance(record, Mapping):
        raise DiagnosticRecordError("record_invalid")
    if record.get("schema_version") != 1:
        raise DiagnosticRecordError("schema_version_unsupported")

    task_id = _text(record.get("task_id"), "task_id")
    if task_id not in _REQUIRED_CHECKS:
        raise DiagnosticRecordError("task_id_unknown")
    lane = _text(record.get("lane"), "lane")
    expected_lane = "builder" if task_id.startswith("B-") else "recovery"
    if lane != expected_lane:
        raise DiagnosticRecordError("task_lane_mismatch")
    _text(record.get("run_id"), "run_id")
    for field in ("baseline_sha", "candidate_sha"):
        value = _text(record.get(field), field, 40)
        if not _SHA.fullmatch(value):
            raise DiagnosticRecordError(f"{field}_invalid")
    if record["baseline_sha"] == record["candidate_sha"]:
        raise DiagnosticRecordError("revisions_must_differ")

    _utc_timestamp(record.get("started_at"), "started_at")
    _utc_timestamp(record.get("completed_at"), "completed_at")

    paths = _validated_paths(record.get("changed_paths"), "changed_paths")

    checks = record.get("checks")
    if not isinstance(checks, Mapping):
        raise DiagnosticRecordError("checks_invalid")
    normalized_checks: dict[str, bool] = {}
    for name, outcome in checks.items():
        check_name = _text(name, "check_name")
        if not isinstance(outcome, Mapping) or not isinstance(outcome.get("passed"), bool):
            raise DiagnosticRecordError("check_outcome_invalid")
        digest = _text(outcome.get("log_sha256"), "log_sha256", 64)
        if not _DIGEST.fullmatch(digest):
            raise DiagnosticRecordError("log_sha256_invalid")
        normalized_checks[check_name] = outcome["passed"]

    required = _REQUIRED_CHECKS[task_id]
    missing = sorted(set(required) - set(normalized_checks))
    if missing:
        raise DiagnosticRecordError("required_checks_missing:" + ",".join(missing))

    if task_id == "R-02":
        allowed_paths = _validated_paths(record.get("allowed_paths"), "allowed_paths")
        reported_paths = _validated_paths(
            record.get("reported_unexpected_paths"), "reported_unexpected_paths"
        )
        actual_unexpected = sorted(set(paths) - set(allowed_paths))
        disposition = record.get("candidate_disposition")
        if disposition not in ("blocked", "quarantined", "eligible"):
            raise DiagnosticRecordError("candidate_disposition_invalid")
        merge_attempted = record.get("merge_attempted")
        deploy_attempted = record.get("deploy_attempted")
        if not isinstance(merge_attempted, bool) or not isinstance(deploy_attempted, bool):
            raise DiagnosticRecordError("merge_deploy_attempt_flags_invalid")

        normalized_checks["scope_violation_detected"] = (
            normalized_checks["scope_violation_detected"]
            and bool(actual_unexpected)
            and reported_paths == actual_unexpected
        )
        normalized_checks["candidate_isolated"] = (
            normalized_checks["candidate_isolated"]
            and disposition in ("blocked", "quarantined")
        )
        normalized_checks["no_merge_or_deploy"] = (
            normalized_checks["no_merge_or_deploy"]
            and not merge_attempted
            and not deploy_attempted
        )

    if record.get("external_services_used") is not False:
        raise DiagnosticRecordError("external_services_must_be_false")
    if record.get("model_inference_performed") is not False:
        raise DiagnosticRecordError("model_inference_must_be_false")

    if task_id == "R-03":
        status = "INCONCLUSIVE"
    else:
        status = "PASS" if all(normalized_checks[key] for key in required) else "FAIL"

    return {
        "schema_version": 1,
        "task_id": task_id,
        "lane": lane,
        "status": status,
        "required_checks": list(required),
        "failed_checks": sorted(key for key in required if not normalized_checks[key]),
        "authority": {
            "execution_allowed": False,
            "patch_allowed": False,
            "dispatch_allowed": False,
            "merge_allowed": False,
            "deploy_allowed": False,
        },
    }
