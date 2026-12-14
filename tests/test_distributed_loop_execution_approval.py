import hashlib
import json

import pytest

from scripts.distributed_loop_execution_approval import (
    ExecutionApprovalError,
    canonical_allowed_paths_sha256,
    validate_task_bound_approval,
)


TASK = {
    "id": "review-coverage-gap-0d0b436268",
    "instruction": "Add one append-only pytest boundary test for load_env_file read failure.",
    "allowed_paths": ["tests/test_macos_kanban_obsidian_readiness.py"],
}
BASE = "7b52c4c9b2e9694b909f4ca3905c200524692d8c"


def approval_fields(task=TASK, base=BASE):
    return {
        "decision": "APPROVE_EXECUTION",
        "task_id": task["id"],
        "allowed_paths_sha256": canonical_allowed_paths_sha256(task["allowed_paths"]),
        "instruction_sha256": hashlib.sha256(task["instruction"].encode("utf-8")).hexdigest(),
        "approval_base_sha": base,
        "workflow_sha": BASE,
    }


def test_exact_single_task_approval_is_accepted():
    result = validate_task_bound_approval({"tasks": [TASK]}, **approval_fields())
    assert result["status"] == "APPROVED"
    assert result["task_id"] == TASK["id"]
    assert result["base_sha"] == BASE


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"decision": "DENY"}, "execution_approval_denied"),
        ({"task_id": "other-task"}, "approval_task_id_mismatch"),
        ({"allowed_paths_sha256": "0" * 64}, "approval_allowed_paths_digest_mismatch"),
        ({"instruction_sha256": "0" * 64}, "approval_instruction_digest_mismatch"),
        ({"approval_base_sha": "0" * 40}, "approval_base_sha_mismatch"),
    ],
)
def test_mismatched_approval_is_rejected(changes, reason):
    fields = approval_fields()
    fields.update(changes)
    with pytest.raises(ExecutionApprovalError, match=reason):
        validate_task_bound_approval({"tasks": [TASK]}, **fields)


def test_multiple_tasks_are_never_authorized_by_one_approval():
    with pytest.raises(ExecutionApprovalError, match="exactly_one_runtime_task_required"):
        validate_task_bound_approval({"tasks": [TASK, TASK]}, **approval_fields())


def test_non_test_path_is_rejected():
    task = {**TASK, "allowed_paths": ["scripts/worker.py"]}
    with pytest.raises(ExecutionApprovalError, match="approval_test_scope_only"):
        validate_task_bound_approval({"tasks": [task]}, **approval_fields(task))


def test_allowed_path_hash_uses_sorted_canonical_json():
    assert canonical_allowed_paths_sha256(["tests/z.py", "tests/a.py"]) == (
        canonical_allowed_paths_sha256(["tests/a.py", "tests/z.py"])
    )


def test_distributed_workflow_verifies_manual_approval_before_task_runner():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    approval = workflow.index("- name: Verify exact task-bound execution approval")
    runner = workflow.index("- name: Run one bounded autonomous task")
    gate = workflow[approval:runner]
    assert approval < runner
    assert "github.event.inputs.execution_approval || 'DENY'" in gate
    assert "approval_task_id" in gate
    assert "approval_allowed_paths_sha256" in gate
    assert "approval_instruction_sha256" in gate
    assert "approval_base_sha" in gate
    assert "scripts.distributed_loop_execution_approval" in gate
