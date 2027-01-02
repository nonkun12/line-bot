from __future__ import annotations

import pytest

from scripts.gemma_review_validation import (
    GemmaReviewValidationError,
    normalize_gemma_review,
)


LINES = [
    {"path": "scripts/example.py", "line_number": 12, "added_line": "dangerous_call()"},
]


def test_valid_approval_without_blockers_is_approved():
    result = normalize_gemma_review(
        {"approved": True, "findings": [], "blockers": []}, LINES
    )
    assert result == {"approved": True, "findings": [], "blockers": []}


def test_approval_with_verified_blocker_is_normalized_to_hold():
    blocker = {
        "path": "scripts/example.py",
        "line_number": 12,
        "added_line": "dangerous_call()",
        "failure": "The call exposes an untrusted input to execution.",
    }
    result = normalize_gemma_review(
        {"approved": True, "findings": [], "blockers": [blocker]}, LINES
    )
    assert result["approved"] is False
    assert len(result["blockers"]) == 1
    assert any("conflicted with verified blockers" in item for item in result["findings"])


def test_blocker_from_another_chunk_is_retained_as_nonblocking_finding():
    blocker = {
        "path": "scripts/example.py",
        "line_number": 99,
        "added_line": "not in this chunk",
        "failure": "Unverified claim.",
    }
    result = normalize_gemma_review(
        {"approved": True, "findings": [], "blockers": [blocker]}, LINES
    )
    assert result["approved"] is True
    assert result["blockers"] == []
    assert any("unverified blocker" in item for item in result["findings"])


@pytest.mark.parametrize(
    ("finding", "reason"),
    [
        (None, "finding_not_string"),
        ({"text": "not a string"}, "finding_not_string"),
        ("   ", "finding_empty"),
        ("x" * 4001, "finding_too_long"),
    ],
)
def test_invalid_finding_reports_specific_fail_closed_reason(finding, reason):
    review = {"approved": True, "findings": [finding], "blockers": []}
    with pytest.raises(GemmaReviewValidationError, match=reason):
        normalize_gemma_review(review, LINES)


@pytest.mark.parametrize(
    "review",
    [
        None,
        {},
        {"approved": "true", "findings": [], "blockers": []},
        {"approved": True, "findings": "bad", "blockers": []},
        {"approved": True, "findings": [], "blockers": [{}] * 6},
    ],
)
def test_malformed_review_never_becomes_approval(review):
    with pytest.raises(GemmaReviewValidationError):
        normalize_gemma_review(review, LINES)
