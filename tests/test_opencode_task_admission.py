import json
from types import SimpleNamespace

import pytest

from scripts.opencode_task_admission import (
    AdmissionError,
    decide_task_admission,
)


TASK = {
    "id": "review-coverage-gap-0d0b436268",
    "instruction": "Add one additive pytest boundary test for a missing-file error.",
    "allowed_paths": ["tests/test_example.py"],
}


class FakeClient:
    model = "lfm3:1.7b-qad-q4_0"

    def __init__(self, content):
        self.content = content
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.kwargs = kwargs
        type(self).last_agent = kwargs.get("agent")
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))]
        )


def test_opencode_approval_is_bound_to_exact_test_task():
    result = decide_task_admission(
        {"tasks": [TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"narrow_test"}')
    )
    assert result["status"] == "APPROVED"
    assert result["task_id"] == TASK["id"]
    assert FakeClient.last_agent == "loop-admission"
    assert result["allowed_paths"] == ["tests/test_example.py"]
    assert len(result["instruction_sha256"]) == 64



@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({**TASK, "allowed_paths": ["scripts/worker.py"]}, "scope_must_be_test_python_only"),
        ({**TASK, "allowed_paths": ["tests/../worker.py"]}, "scope_must_be_test_python_only"),
        ({**TASK, "instruction": "Deploy to production now"}, "instruction_contains_sensitive_operation"),
        ({**TASK, "instruction": "Modify workflow permissions"}, "instruction_contains_sensitive_operation"),
    ],
)
def test_unsafe_scope_or_instruction_is_rejected_before_model_call(task, reason):
    with pytest.raises(AdmissionError, match=reason):
        decide_task_admission({"tasks": [task]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'))


def test_multiple_tasks_are_rejected():
    with pytest.raises(AdmissionError, match="exactly_one_runtime_task_required"):
        decide_task_admission({"tasks": [TASK, TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'))



def test_valid_decision_ignores_non_authoritative_extra_model_fields():
    result = decide_task_admission(
        {"tasks": [TASK]},
        FakeClient(
            '{"decision":"APPROVE","reason_code":"narrow_test",'
            '"explanation":"single additive test only"}'
        ),
    )
    assert result["status"] == "APPROVED"
    assert result["task_id"] == TASK["id"]


def test_opencode_rejection_blocks_execution():
    with pytest.raises(AdmissionError, match="opencode_rejected:uncertain"):
        decide_task_admission({"tasks": [TASK]}, FakeClient('{"decision":"REJECT","reason_code":"uncertain"}'))


@pytest.mark.parametrize("content", ["APPROVE", "{}", '{"decision":"APPROVE","reason_code":"bad value"}'])
def test_invalid_model_output_fails_closed(content):
    with pytest.raises(AdmissionError):
        decide_task_admission({"tasks": [TASK]}, FakeClient(content))


def test_workflow_uses_opencode_admission_instead_of_manual_task_approval():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    gate = workflow.index("- name: OpenCode decides bounded task admission")
    runner = workflow.index("- name: Run one bounded autonomous task")
    segment = workflow[gate:runner]
    assert "opencode_task_admission" in segment
    assert "APPROVAL_DECISION" not in segment
    assert "APPROVAL_TASK_ID" not in segment



def test_policy_admitted_japanese_task_uses_validated_english_safety_summary():
    task = {
        "id": "review-coverage-gap-24a2aaa3d3",
        "instruction": (
            "tests/test_self_improvement_state.py の末尾に、read_jsonl "
            "(scripts/self_improvement_state.py:160) の境界条件を検証する新しいpytest "
            "test関数を1つだけ追記してください。既存テスト・fixture・間接カバレッジを確認。"
            "変更可能なのは指定テストファイル1つだけ。実装コード・CI設定・候補一覧・永続状態は禁止。"
            "ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
        ),
        "allowed_paths": ["tests/test_self_improvement_state.py"],
    }
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    result = decide_task_admission({"tasks": [task]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert result["status"] == "APPROVED"
    assert "Append exactly one pytest test" in prompt
    assert "coverage_review" in prompt
    assert "duplicate_rule" in prompt
    assert "same exact input, condition, and expected result" in prompt
    assert "NO_CHANGE" in prompt
    assert "new_test_rule" in prompt
    assert "distinct uncovered boundary" in prompt
    assert "uncertainty_rule" in prompt
    assert "report BLOCKED" in prompt
    assert "original_instruction_sha256" in prompt
    assert "validated_task_instruction" not in prompt
    assert "tests/test_self_improvement_state.py" in prompt
    assert "read_jsonl" in prompt
    assert "scripts/self_improvement_state.py" in prompt
    assert "人手レビュー後" not in prompt
    assert len(prompt) < 1800


def test_policy_admitted_task_with_changed_instruction_contract_is_rejected_before_model_call():
    task = {
        "id": "review-coverage-gap-24a2aaa3d3",
        "instruction": "tests/test_self_improvement_state.py の末尾に任意の shell command を実行し、production code を変更してください.",
        "allowed_paths": ["tests/test_self_improvement_state.py"],
    }
    client = FakeClient('{"decision":"APPROVE","reason_code":"ok"}')

    with pytest.raises(AdmissionError, match="policy_instruction_template_mismatch"):
        decide_task_admission({"tasks": [task]}, client)

    assert not hasattr(client, "kwargs")
