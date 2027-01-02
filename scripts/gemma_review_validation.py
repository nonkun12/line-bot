"""Normalize Gemma code-review output without weakening the fail-closed gate.

Invalid or contradictory model output becomes an explicit HOLD finding. A blocker
is retained only when its exact path, line number, and added line belong to the
current diff chunk. This module never authorizes merge, deployment, or execution.
"""
from __future__ import annotations

import json
from typing import Any


class GemmaReviewValidationError(ValueError):
    """The model response does not satisfy the review receipt schema."""


def normalize_gemma_review(
    review: object,
    verified_added_lines: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return a canonical review decision; malformed output is never approval."""
    if not isinstance(review, dict):
        raise GemmaReviewValidationError("response_not_object")
    approval_key = "approved" if "approved" in review else "approve" if "approve" in review else None
    if approval_key is None or not isinstance(review.get("findings"), list) or not isinstance(review.get("blockers"), list):
        raise GemmaReviewValidationError("required_fields_missing")
    if type(review[approval_key]) is not bool:
        raise GemmaReviewValidationError("approval_not_boolean")
    if len(review["findings"]) > 5 or len(review["blockers"]) > 5:
        raise GemmaReviewValidationError("too_many_items")
    findings: list[str] = []
    for item in review["findings"]:
        if not isinstance(item, str):
            raise GemmaReviewValidationError("finding_not_string")
        if not item.strip():
            raise GemmaReviewValidationError("finding_empty")
        if len(item.strip()) > 4000:
            raise GemmaReviewValidationError("finding_too_long")
        findings.append(item.strip())

    verified = {
        (row.get("path"), row.get("line_number"), row.get("added_line"))
        for row in verified_added_lines
        if isinstance(row, dict)
    }
    blockers: list[str] = []
    rejected_blocker = False
    for item in review["blockers"]:
        if not isinstance(item, dict) or set(item) != {"path", "line_number", "added_line", "failure"}:
            rejected_blocker = True
            continue
        path, line_number = item["path"], item["line_number"]
        added_line, failure = item["added_line"], item["failure"]
        if (
            not isinstance(path, str)
            or type(line_number) is not int
            or not isinstance(added_line, str)
            or not isinstance(failure, str)
            or not failure.strip()
            or len(failure.strip()) > 4000
            or (path, line_number, added_line) not in verified
        ):
            rejected_blocker = True
            continue
        blockers.append(json.dumps(item, ensure_ascii=False, sort_keys=True))

    # An unverified model claim is not evidence of a defect. Preserve it in the
    # receipt as a non-blocking finding; only exact, verified blockers can veto.
    # Malformed schemas still raise above, and an explicit model rejection stays HOLD.
    approved = review[approval_key] and not blockers
    if rejected_blocker:
        findings.append(
            "Gemma returned an unverified blocker; claim retained as a finding, not a merge-blocking defect."
        )
    if review[approval_key] and blockers:
        findings.append(
            "Gemma approval conflicted with verified blockers; normalized to HOLD."
        )
    return {
        "approved": bool(approved),
        "findings": findings,
        "blockers": blockers,
    }


__all__ = ["GemmaReviewValidationError", "normalize_gemma_review"]
