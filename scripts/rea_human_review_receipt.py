"""Build task-bound human REA review receipts from trusted GitHub evidence.

This module is a validator/projection only. It never authorizes execution, patching,
HOLD clearing, merge, deployment, or queue completion.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

_SHA = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_ALLOWED_PERMISSION = {"admin", "maintain", "write"}


def _timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(field + "_missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError(field + "_invalid") from None
    if parsed.tzinfo is None:
        raise ValueError(field + "_timezone_missing")
    return parsed


def _digest(value: object, field: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise ValueError(field + "_invalid")
    return value


def build_rea_human_review_receipt(
    *,
    repository: str,
    default_branch: str,
    handoff_run: dict[str, Any],
    handoff: dict[str, Any],
    review_pr: dict[str, Any],
    review: dict[str, Any],
    reviewer_permission: str,
    review_history: list[dict[str, Any]],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate a maintainer approval on the exact candidate after REA handoff."""
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository_invalid")
    if not isinstance(default_branch, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", default_branch):
        raise ValueError("default_branch_invalid")
    if not isinstance(handoff_run, dict) or not isinstance(handoff, dict):
        raise ValueError("handoff_evidence_shape_invalid")
    run_id = handoff_run.get("id")
    run_attempt = handoff_run.get("run_attempt")
    if (
        type(run_id) is not int or run_id <= 0
        or type(run_attempt) is not int or run_attempt <= 0
        or handoff_run.get("repository", {}).get("full_name") != repository
        or handoff_run.get("path") != ".github/workflows/rea-verification-handoff.yml"
        or handoff_run.get("event") != "workflow_run"
        or handoff_run.get("status") != "completed"
        or handoff_run.get("conclusion") != "success"
        or handoff_run.get("head_branch") != default_branch
        or not isinstance(handoff_run.get("head_sha"), str)
        or not _SHA.fullmatch(handoff_run["head_sha"])
    ):
        raise ValueError("trusted_handoff_run_identity_invalid")
    if (
        handoff.get("schema_version") != 1
        or handoff.get("gate") != "REVIEW_REQUIRED"
        or handoff.get("reason_code") != "independent_diff_scan_passed_human_review_required"
        or any(handoff.get(key) is not False for key in (
            "execution_authorized", "patch_authorized",
            "hold_clear_authorized", "merge_deploy_authorized",
        ))
    ):
        raise ValueError("handoff_not_reviewable_or_authority_violation")

    task_id = handoff.get("task_id")
    base_sha = handoff.get("base_sha")
    candidate_sha = handoff.get("candidate_sha")
    nonce = handoff.get("run_nonce")
    if (
        not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id)
        or not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha)
        or not isinstance(candidate_sha, str) or not _SHA.fullmatch(candidate_sha)
        or not isinstance(nonce, str) or not _NONCE.fullmatch(nonce)
        or handoff.get("produced_sha") != candidate_sha
        or not isinstance(handoff.get("source_run_id"), int)
        or handoff.get("candidate_branch") != "rea-candidate/" + str(handoff.get("source_run_id"))
        or type(handoff.get("source_run_id")) is not int or handoff["source_run_id"] <= 0
        or type(handoff.get("source_run_attempt")) is not int or handoff["source_run_attempt"] <= 0
        or type(handoff.get("verification_run_id")) is not int or handoff["verification_run_id"] <= 0
        or type(handoff.get("verification_run_attempt")) is not int or handoff["verification_run_attempt"] <= 0
    ):
        raise ValueError("handoff_task_identity_invalid")
    lease = handoff.get("lease_binding")
    if (
        not isinstance(lease, dict)
        or lease.get("task_id") != task_id
        or lease.get("base_sha") != base_sha
        or lease.get("produced_sha") != candidate_sha
        or not isinstance(lease.get("lease_id"), str) or not _HEX64.fullmatch(lease["lease_id"])
        or not isinstance(lease.get("lease_owner"), str) or not lease["lease_owner"]
        or lease.get("lease_run_id") != str(handoff["source_run_id"])
        or not isinstance(lease.get("lease_expires_at"), str)
    ):
        raise ValueError("handoff_lease_binding_invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("review_validation_time_timezone_missing")
    lease_expiry = _timestamp(lease["lease_expires_at"], "lease_expires_at")
    if lease_expiry <= current:
        raise ValueError("handoff_lease_expired")
    diff_digest = _digest(handoff.get("diff_scan_sha256"), "diff_scan_sha256")
    candidate_digest = _digest(handoff.get("candidate_evidence_sha256"), "candidate_evidence_sha256")
    verification_digest = _digest(handoff.get("receipt_sha256"), "verification_receipt_sha256")

    if not isinstance(review_pr, dict):
        raise ValueError("review_pr_shape_invalid")
    head = review_pr.get("head") if isinstance(review_pr.get("head"), dict) else {}
    base = review_pr.get("base") if isinstance(review_pr.get("base"), dict) else {}
    author = review_pr.get("user") if isinstance(review_pr.get("user"), dict) else {}
    if (
        review_pr.get("state") != "open"
        or review_pr.get("draft") is not False
        or review_pr.get("merged") is not False
        or base.get("ref") != default_branch
        or (base.get("repo") or {}).get("full_name") != repository
        or (head.get("repo") or {}).get("full_name") != repository
        or head.get("sha") != candidate_sha
        or head.get("ref") != handoff.get("candidate_branch")
        or not isinstance(review_pr.get("number"), int)
        or review_pr["number"] <= 0
    ):
        raise ValueError("review_pr_candidate_binding_invalid")
    if not isinstance(review, dict) or type(review.get("id")) is not int or review["id"] <= 0:
        raise ValueError("review_record_invalid")
    reviewer = review.get("user") if isinstance(review.get("user"), dict) else {}
    reviewer_id = reviewer.get("id")
    reviewer_login = reviewer.get("login")
    if (
        review.get("state") != "APPROVED"
        or review.get("commit_id") != candidate_sha
        or type(reviewer_id) is not int or reviewer_id <= 0
        or not isinstance(reviewer_login, str) or not reviewer_login
        or reviewer_id == author.get("id")
        or reviewer_permission not in _ALLOWED_PERMISSION
    ):
        raise ValueError("human_review_not_authoritative_or_sha_bound")
    if not isinstance(review_history, list) or not review_history:
        raise ValueError("review_history_missing")
    latest = review_history[-1]
    if (
        not isinstance(latest, dict)
        or latest.get("id") != review.get("id")
        or latest.get("state") != "APPROVED"
        or latest.get("commit_id") != candidate_sha
    ):
        raise ValueError("approved_review_not_latest_pr_decision")
    submitted = _timestamp(review.get("submitted_at"), "review_submitted_at")
    completed = _timestamp(handoff_run.get("updated_at"), "handoff_completed_at")
    if submitted < completed:
        raise ValueError("human_review_precedes_rea_handoff")

    identity = {
        "repository": repository,
        "task_id": task_id,
        "base_sha": base_sha,
        "candidate_sha": candidate_sha,
        "candidate_branch": handoff["candidate_branch"],
        "run_nonce": nonce,
        "source_run_id": handoff["source_run_id"],
        "source_run_attempt": handoff["source_run_attempt"],
        "verification_run_id": handoff["verification_run_id"],
        "verification_run_attempt": handoff["verification_run_attempt"],
        "handoff_run_id": run_id,
        "handoff_run_attempt": run_attempt,
        "lease_id": lease["lease_id"],
        "lease_owner": lease["lease_owner"],
        "lease_run_id": lease["lease_run_id"],
        "lease_expires_at": lease["lease_expires_at"],
        "review_pr_number": review_pr["number"],
        "review_id": review["id"],
        "reviewer_id": reviewer_id,
        "reviewer_login": reviewer_login,
        "reviewer_permission": reviewer_permission,
        "reviewed_commit_sha": candidate_sha,
        "review_submitted_at": review["submitted_at"],
        "diff_scan_sha256": diff_digest,
        "candidate_evidence_sha256": candidate_digest,
        "verification_receipt_sha256": verification_digest,
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "schema_version": 1,
        **identity,
        "decision": "HUMAN_REVIEW_APPROVED",
        "status": "REVIEWED",
        "receipt_sha256": hashlib.sha256(canonical).hexdigest(),
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "queue_completion_authorized": False,
    }
