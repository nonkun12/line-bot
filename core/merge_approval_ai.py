"""Fail-closed, SHA-bound merge approval candidate evaluator.

This module never merges, changes branch protection, clears HOLD, or grants
execution/patch/deploy authority. It only emits a review candidate after
independent evidence has been supplied by trusted callers.
"""
from __future__ import annotations

import re
from typing import Any

_SHA = re.compile(r"^[0-9a-f]{40}$")
_REQUIRED_CHECKS = ("pytest", "ai_code_review", "rea_independent_verification")


def _hold(reason: str) -> dict[str, Any]:
    return {
        "status": "HOLD",
        "reason_code": reason,
        "merge_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
    }


def normalize_github_reviews(pull_request: object, reviews: object) -> list[dict[str, Any]]:
    """Normalize raw GitHub REST review records into SHA-bound decisions.

    Call only with pull-request metadata and review records fetched directly
    from the trusted GitHub API. Pending, malformed, stale, and non-approved
    reviews are retained as non-approvals so they cannot silently count.
    """
    if not isinstance(pull_request, dict) or not isinstance(reviews, list):
        return []
    sha = pull_request.get("head_sha")
    author = pull_request.get("author")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return []
    if not isinstance(author, str) or not author.strip():
        return []

    normalized: list[dict[str, Any]] = []
    for review in reviews:
        if not isinstance(review, dict):
            normalized.append({"decision": "INVALID"})
            continue
        user = review.get("user")
        login = user.get("login") if isinstance(user, dict) else None
        user_id = user.get("id") if isinstance(user, dict) else None
        submitted_at = review.get("submitted_at")
        commit_id = review.get("commit_id")
        state = review.get("state")
        valid_identity = (
            isinstance(login, str) and bool(login.strip())
            and isinstance(user_id, int) and not isinstance(user_id, bool)
            and user_id > 0
            and isinstance(submitted_at, str) and bool(submitted_at.strip())
        )
        normalized.append({
            "reviewer": login if valid_identity else None,
            "reviewer_id": user_id if valid_identity else None,
            "decision": "APPROVE" if state == "APPROVED" else state,
            "head_sha": commit_id,
            "independent": valid_identity and login.strip().casefold() != author.strip().casefold(),
        })
    return normalized


def evaluate_merge_approval_candidate(
    pull_request: object,
    checks: object,
    reviewer_decisions: object,
    rea_evidence: object,
    *,
    stop_state: str,
    hold_state: str,
) -> dict[str, Any]:
    """Evaluate trusted, already-fetched PR/check/reviewer/REA evidence.

    All evidence must refer to the exact PR head SHA. Reviewer identities must
    be distinct and must not include the PR author. GitHub login comparisons
    are case-insensitive. A PASS is only a candidate for a separate
    human/device-signed approval flow, never merge authority.
    """
    if not isinstance(pull_request, dict):
        return _hold("pull_request_metadata_missing")
    sha = pull_request.get("head_sha")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return _hold("pull_request_head_sha_invalid")
    if pull_request.get("state") != "open":
        return _hold("pull_request_not_open")
    if pull_request.get("base_ref") != "main":
        return _hold("pull_request_base_not_main")
    if pull_request.get("draft") is not False:
        return _hold("pull_request_is_draft_or_unknown")
    if pull_request.get("mergeable") is not True:
        return _hold("pull_request_not_confirmed_mergeable")
    author = pull_request.get("author")
    if not isinstance(author, str) or not author.strip():
        return _hold("pull_request_author_missing")
    author_key = author.strip().casefold()

    if stop_state != "INACTIVE":
        return _hold("stop_state_not_inactive")
    if hold_state != "CLEAR":
        return _hold("global_hold_not_clear")

    if not isinstance(checks, dict):
        return _hold("required_checks_missing")
    for name in _REQUIRED_CHECKS:
        item = checks.get(name)
        if not isinstance(item, dict):
            return _hold(f"check_missing:{name}")
        if item.get("status") != "success" or item.get("head_sha") != sha:
            return _hold(f"check_not_success_for_head:{name}")

    if not isinstance(reviewer_decisions, list) or len(reviewer_decisions) < 2:
        return _hold("independent_reviews_insufficient")
    reviewers: set[str] = set()
    reviewer_ids: set[int] = set()
    for decision in reviewer_decisions:
        if not isinstance(decision, dict):
            return _hold("review_decision_invalid")
        identity = decision.get("reviewer")
        reviewer_id = decision.get("reviewer_id")
        if not isinstance(identity, str) or not identity.strip():
            return _hold("review_decision_not_independent_sha_bound")
        identity_key = identity.strip().casefold()
        if (
            identity_key == author_key or identity_key in reviewers
            or not isinstance(reviewer_id, int) or isinstance(reviewer_id, bool)
            or reviewer_id <= 0 or reviewer_id in reviewer_ids
            or decision.get("decision") != "APPROVE"
            or decision.get("head_sha") != sha
            or decision.get("independent") is not True
        ):
            return _hold("review_decision_not_independent_sha_bound")
        reviewers.add(identity_key)
        reviewer_ids.add(reviewer_id)

    if not isinstance(rea_evidence, dict):
        return _hold("rea_evidence_missing")
    if (
        rea_evidence.get("status") != "PASS"
        or rea_evidence.get("verified_sha") != sha
        or rea_evidence.get("independent") is not True
        or rea_evidence.get("merge_deploy_authorized") is not False
    ):
        return _hold("rea_evidence_not_pass_for_exact_head")

    return {
        "status": "APPROVAL_CANDIDATE",
        "reason_code": "all_independent_gates_passed",
        "pull_request_number": pull_request.get("number"),
        "head_sha": sha,
        "reviewers": sorted(reviewers),
        "merge_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "requires_human_signed_approval": True,
    }


__all__ = ["evaluate_merge_approval_candidate", "normalize_github_reviews"]
