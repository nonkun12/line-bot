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
