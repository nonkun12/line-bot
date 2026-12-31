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


def test_blocker_from_another_chunk_is_rejected_and_holds():
    blocker = {
        "path": "scripts/example.py",
        "line_number": 99,
        "added_line": "not in this chunk",
        "failure": "Unverified claim.",
    }
    result = normalize_gemma_review(
        {"approved": True, "findings": [], "blockers": [blocker]}, LINES
    )
    assert result["approved"] is False
    assert result["blockers"] == []
    assert any("did not match an exact added line" in item for item in result["findings"])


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
