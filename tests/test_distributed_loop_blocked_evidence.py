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



def _finalized_blocked_fixture() -> tuple[list[dict], dict]:
    row = {
        "status": "BLOCKED",
        "task_id": "safe-task-001",
        "task_completed": False,
        "finalization_state": "FINALIZED_BLOCKED",
        "base_sha": SHA,
        "produced_sha": "b" * 40,
        "failure_reason": "rea_artifact_hold",
    }
    reconciliation = {
        "status": "BLOCKED",
        "task_completed": False,
        "completion_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "recovery_ai_resume_authorized": False,
        "recovery_ai_hold_preserved": True,
        "human_review_required": True,
        "reason": "independent_verification_or_finalization_guard_blocked",
    }
    return [row], reconciliation


def test_finalized_blocked_unpublished_candidate_is_safe_noop() -> None:
    rows, reconciliation = _finalized_blocked_fixture()
    from scripts.distributed_loop_blocked_evidence import (
        is_verified_postgeneration_finalized_block,
    )
    assert is_verified_postgeneration_finalized_block(
        rows, reconciliation=reconciliation, expected_sha=SHA,
        publish_outcome="skipped", candidate_published="false",
    )


def test_finalized_blocked_rejects_authority_publish_or_hold_mismatch() -> None:
    from scripts.distributed_loop_blocked_evidence import (
        is_verified_postgeneration_finalized_block,
    )
    rows, reconciliation = _finalized_blocked_fixture()
    for key, value in (
        ("execution_authorized", True),
        ("patch_authorized", True),
        ("hold_clear_authorized", True),
        ("merge_deploy_authorized", True),
        ("recovery_ai_resume_authorized", True),
        ("recovery_ai_hold_preserved", False),
        ("human_review_required", False),
    ):
        changed = {**reconciliation, key: value}
        assert not is_verified_postgeneration_finalized_block(
            rows, reconciliation=changed, expected_sha=SHA,
            publish_outcome="skipped", candidate_published="false",
        )
    assert not is_verified_postgeneration_finalized_block(
        rows, reconciliation=reconciliation, expected_sha=SHA,
        publish_outcome="success", candidate_published="false",
    )
    assert not is_verified_postgeneration_finalized_block(
        rows, reconciliation=reconciliation, expected_sha=SHA,
        publish_outcome="skipped", candidate_published="true",
    )


def test_finalized_blocked_rejects_dirty_identity_and_nonblocked_rows() -> None:
    from scripts.distributed_loop_blocked_evidence import (
        is_verified_postgeneration_finalized_block,
    )
    rows, reconciliation = _finalized_blocked_fixture()
    bad_rows = [
        [{**rows[0], "base_sha": "c" * 40}],
        [{**rows[0], "task_completed": True}],
        [{**rows[0], "status": "PASS"}],
        [{**rows[0], "finalization_state": "FINALIZED"}],
        [{**rows[0], "produced_sha": "not-a-sha"}],
        [{**rows[0], "failure_reason": "other"}],
        rows + rows,
    ]
    for bad in bad_rows:
        assert not is_verified_postgeneration_finalized_block(
            bad, reconciliation=reconciliation, expected_sha=SHA,
            publish_outcome="skipped", candidate_published="false",
        )
