import json
from types import SimpleNamespace

import pytest

from scripts.opencode_merge_decision import (
    MergeDecisionError,
    decide_merge,
    validate_merge_evidence,
)


REQUIRED = ("Pytest", "AI Code Review", "Python syntax scan", "REA Independent Verification")
HEAD_SHA = "a" * 40
RUNS = [
    {"name": name, "head_sha": HEAD_SHA, "status": "completed", "conclusion": "success", "created_at": "2026-12-14T10:00:00Z"}
    for name in REQUIRED
]
FILES = ["core/example.py"]
DIFF = "diff --git a/core/example.py b/core/example.py\n+safe change\n"


class FakeClient:
    model = "lfm3:1.7b-qad-q4_0"

    def __init__(self, content):
        self.content = content
        self.chat = SimpleNamespace(completions=self)

    def create(self, **_kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))])


def test_merge_requires_all_four_successful_workflows():
    validate_merge_evidence(RUNS, FILES, DIFF, HEAD_SHA)


@pytest.mark.parametrize(
    ("runs", "files", "diff", "reason"),
    [
        (RUNS[:-1], FILES, DIFF, "required_workflow_missing"),
        ([{**r, "conclusion": "failure"} if r["name"] == "Pytest" else r for r in RUNS], FILES, DIFF, "required_workflow_not_success"),
        (RUNS, [".env"], DIFF, "sensitive_path_changed"),
        (RUNS, FILES, "", "diff_missing_or_too_large"),
        (RUNS, ["../outside.py"], DIFF, "changed_path_invalid"),
    ],
)
def test_merge_hard_prerequisites_fail_closed(runs, files, diff, reason):
    with pytest.raises(MergeDecisionError, match=reason):
        validate_merge_evidence(runs, files, diff, HEAD_SHA)


def test_checks_from_another_head_sha_cannot_authorize_merge():
    stale_runs = [{**run, "head_sha": "b" * 40} for run in RUNS]
    with pytest.raises(MergeDecisionError, match="required_workflow_missing"):
        validate_merge_evidence(stale_runs, FILES, DIFF, HEAD_SHA)


def test_opencode_approves_only_after_all_required_checks_pass():
    result = decide_merge(
        RUNS, FILES, DIFF,
        FakeClient('{"decision":"APPROVE_MERGE","reason_code":"checks_and_diff_verified"}'),
        HEAD_SHA,
    )
    assert result == {
        "status": "APPROVED",
        "decision": "APPROVE_MERGE",
        "reason_code": "checks_and_diff_verified",
    }


def test_opencode_rejection_blocks_merge():
    with pytest.raises(MergeDecisionError, match="opencode_rejected:regression"):
        decide_merge(RUNS, FILES, DIFF, FakeClient('{"decision":"REJECT_MERGE","reason_code":"regression"}'), HEAD_SHA)


@pytest.mark.parametrize("content", ["APPROVE_MERGE", "{}", '{"decision":"APPROVE_MERGE","reason_code":"bad value"}'])
def test_invalid_model_output_blocks_merge(content):
    with pytest.raises(MergeDecisionError):
        decide_merge(RUNS, FILES, DIFF, FakeClient(content), HEAD_SHA)
