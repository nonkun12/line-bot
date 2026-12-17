from __future__ import annotations

from scripts.distributed_loop_blocked_evidence import (
    is_verified_nonmutating_safety_block,
    is_verified_preexecution_approval_block,
)

SHA = "a" * 40


def test_nonmutating_safety_block_requires_blocked_status_and_unchanged_sha() -> None:
    row = {
        "status": "BLOCKED",
        "task_id": "safe-task-001",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": "control_tower_gate_blocked",
    }
    assert is_verified_nonmutating_safety_block([row], expected_sha=SHA)


def test_nonmutating_safety_block_rejects_changed_produced_sha() -> None:
    row = {
        "status": "BLOCKED",
        "task_id": "safe-task-001",
        "base_sha": SHA,
        "produced_sha": "b" * 40,
        "failure_reason": "control_tower_gate_blocked",
    }
    assert not is_verified_nonmutating_safety_block([row], expected_sha=SHA)


def test_nonmutating_safety_block_rejects_pass_and_missing_reason() -> None:
    base = {
        "status": "PASS",
        "task_id": "safe-task-001",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": "control_tower_gate_blocked",
    }
    missing_reason = {**base, "status": "BLOCKED", "failure_reason": ""}
    assert not is_verified_nonmutating_safety_block([base], expected_sha=SHA)
    assert not is_verified_nonmutating_safety_block([missing_reason], expected_sha=SHA)


def test_nonmutating_safety_block_rejects_empty_or_oversized_rows() -> None:
    row = {
        "status": "BLOCKED",
        "task_id": "safe-task-001",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": "control_tower_gate_blocked",
    }
    assert not is_verified_nonmutating_safety_block([], expected_sha=SHA)
    assert not is_verified_nonmutating_safety_block([row] * 5, expected_sha=SHA)


def test_approval_block_contract_remains_strict() -> None:
    row = {
        "status": "BLOCKED",
        "exit_code": 81,
        "task_id": "safe-task-001",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": "guarded_runtime_gate:execution_approval:approval_missing_invalid_or_consumed",
        "gate_evidence": {
            "gate": "BLOCKED",
            "gate_name": "execution_approval",
            "exit_code": 81,
            "reason_code": "approval_missing_invalid_or_consumed",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    assert is_verified_preexecution_approval_block([row], expected_sha=SHA)


def test_approval_block_accepts_current_independent_gate_reason() -> None:
    reason = "independent_execution_approval_missing_or_invalid"
    row = {
        "status": "BLOCKED",
        "exit_code": 81,
        "task_id": "safe-task-002",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": f"guarded_runtime_gate:execution_approval:{reason}",
        "gate_evidence": {
            "gate": "BLOCKED",
            "gate_name": "execution_approval",
            "exit_code": 81,
            "reason_code": reason,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    assert is_verified_preexecution_approval_block([row], expected_sha=SHA)



def test_approval_block_accepts_catalog_execution_preapproval_missing_or_invalid() -> None:
    reason = "catalog_execution_preapproval_missing_or_invalid"
    row = {
        "status": "BLOCKED",
        "exit_code": 81,
        "task_id": "safe-task-catalog-approval",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": f"guarded_runtime_gate:execution_approval:{reason}",
        "gate_evidence": {
            "gate": "BLOCKED",
            "gate_name": "execution_approval",
            "exit_code": 81,
            "reason_code": reason,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    assert is_verified_preexecution_approval_block([row], expected_sha=SHA)


def test_approval_block_rejects_unrecognized_reason_code() -> None:
    reason = "unexpected_approval_state"
    row = {
        "status": "BLOCKED",
        "exit_code": 81,
        "task_id": "safe-task-003",
        "base_sha": SHA,
        "produced_sha": SHA,
        "failure_reason": f"guarded_runtime_gate:execution_approval:{reason}",
        "gate_evidence": {
            "gate": "BLOCKED",
            "gate_name": "execution_approval",
            "exit_code": 81,
            "reason_code": reason,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    }
    assert not is_verified_preexecution_approval_block([row], expected_sha=SHA)
