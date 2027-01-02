import json
from pathlib import Path

from core.distributed_loop_contract import (
    VALID_GATE_STATUSES,
    VALID_NEXT_ACTIONS,
    load_contract,
    parse_command,
    parse_issue_comment,
    apply_run_local_execution_approval,
    task_target,
    decision_transition_allowed,
    matches_task_id,
)


def test_exact_command_contract_preserves_role_and_single_task_boundaries():
    assert parse_command(
        "/distributed-loop execute_task_id=task-123 confirm_execution=true reviewed=true"
    ) == {"kind": "execution_approval", "task_id": "task-123", "max_tasks": 1}
    assert parse_issue_comment(
        "/distributed-loop execute_task_id=task-123 confirm_execution=true reviewed=true",
        "OWNER",
    ) == {"kind": "execution_approval", "task_id": "task-123", "max_tasks": 1}
    assert parse_issue_comment(
        "/distributed-loop execute_task_id=task-123 confirm_execution=true reviewed=true",
        "MEMBER",
    ) is None
    assert parse_issue_comment(
        "/distributed-loop task_id=task-123", "COLLABORATOR"
    ) == {"kind": "catalog_admission", "task_id": "task-123", "max_tasks": 1}
    assert parse_issue_comment(
        "/distributed-loop resume_task_id=Task.A confirm_cause_fixed=true reviewed=true",
        "OWNER",
    ) == {"kind": "resume", "task_id": "Task.A", "max_tasks": 1}
    assert parse_issue_comment("/orca-task task_id=orca.123", "MEMBER") == {
        "kind": "orca_task_claim", "task_id": "orca.123", "max_tasks": 1
    }
    assert matches_task_id("orca.123", "orca_task_id_pattern")
    assert not matches_task_id("bad id", "orca_task_id_pattern")


def test_command_contract_rejects_malformed_or_unreviewed_commands():
    invalid = [
        "/distributed-loop execute_task_id=UPPER confirm_execution=true reviewed=true",
        "/distributed-loop execute_task_id=bad confirm_execution=true",
        "/distributed-loop execute_task_id=bad confirm_execution=true reviewed=true extra",
        "/distributed-loop execute_task_id=bad confirm_execution=false reviewed=true",
    ]
    assert all(parse_issue_comment(value, "OWNER") is None for value in invalid)


def test_task_target_and_source_allowlists_have_one_canonical_owner():
    contract = load_contract()
    assert len(contract["task_targets"]) >= 60
    assert task_target("agent-events-empty-payload-immutable-20261230-r2") == "tests/test_agent_events.py"
    assert task_target("agent-parent-task-id-max-boundary-accept-20261231") == "tests/test_agent_events.py"
    assert task_target("render-client-service-readiness-deadline-timeout-20261231") == "tests/test_render_client.py"
    assert task_target("render-health-probe-no-redirect-regression-20261231") == "tests/test_render_client.py"
    assert contract["task_sources"]["render-health-probe-no-redirect-regression-20261231"] == [
        "render_client.py", "_mcp_http_is_hibernate_rate_limited"
    ]
    assert task_target("unregistered-task") is None
    assert contract["task_sources"]["agent-events-empty-payload-immutable-20261230-r2"] == [
        "core/agent_events.py", "AgentEvent.__post_init__"
    ]
    assert contract["task_sources"]["agent-parent-task-id-max-boundary-accept-20261231"] == [
        "core/agent_events.py", "AgentEvent.__post_init__"
    ]


def test_gate_states_and_task_state_transitions_are_canonical():
    assert VALID_GATE_STATUSES == frozenset({"PASS", "BLOCKED", "NOT_RUN"})
    assert VALID_NEXT_ACTIONS == frozenset({"OBSERVE_ONLY", "SELECT_REGISTERED_TASK", "HOLD", "NOT_RUN"})
    transitions = load_contract()["state_transitions"]
    assert "SELECT_REGISTERED_TASK" in transitions["PASS"]
    assert "SELECT_REGISTERED_TASK" not in transitions["BLOCKED"]
    assert decision_transition_allowed("PASS", "SELECT_REGISTERED_TASK")
    assert not decision_transition_allowed("BLOCKED", "SELECT_REGISTERED_TASK")


def test_control_tower_decision_consumes_canonical_gate_state_sets():
    source = Path("core/control_tower_decision.py").read_text(encoding="utf-8")
    assert "VALID_GATE_STATUSES" in source
    assert "VALID_NEXT_ACTIONS" in source
    assert "decision_transition_allowed" in source


def _execution_approval_catalog(*, allowed_paths=None, approved=False):
    return {
        "version": 1,
        "tasks": [{
            "id": "review-coverage-gap-d899162953",
            "instruction": "Add one bounded regression test.",
            "allowed_paths": allowed_paths or ["tests/test_self_improvement_state.py"],
            "execution_approved": approved,
        }],
    }


def test_owner_execution_approval_is_run_local_and_task_bound():
    catalog = _execution_approval_catalog()
    approved, task_id = apply_run_local_execution_approval(
        catalog,
        "/distributed-loop execute_task_id=review-coverage-gap-d899162953 confirm_execution=true reviewed=true",
        "OWNER",
    )

    assert task_id == "review-coverage-gap-d899162953"
    assert approved["tasks"][0]["execution_approved"] is True
    assert catalog["tasks"][0]["execution_approved"] is False
    assert approved is not catalog
    assert task_target(task_id) == "tests/test_self_improvement_state.py"
    assert load_contract()["task_sources"][task_id] == [
        "scripts/self_improvement_state.py", "atomic_write_jsonl"
    ]


def test_non_owner_cannot_create_run_local_execution_approval():
    catalog = _execution_approval_catalog()
    unchanged, task_id = apply_run_local_execution_approval(
        catalog,
        "/distributed-loop execute_task_id=review-coverage-gap-d899162953 confirm_execution=true reviewed=true",
        "MEMBER",
    )

    assert task_id is None
    assert unchanged["tasks"][0]["execution_approved"] is False
    assert catalog["tasks"][0]["execution_approved"] is False


def test_run_local_execution_approval_rejects_scope_mismatch():
    catalog = _execution_approval_catalog(allowed_paths=["tests/test_other.py"])

    import pytest
    with pytest.raises(ValueError, match="task definition mismatch"):
        apply_run_local_execution_approval(
            catalog,
            "/distributed-loop execute_task_id=review-coverage-gap-d899162953 confirm_execution=true reviewed=true",
            "OWNER",
        )


def test_run_local_execution_approval_rejects_duplicate_task_ids():
    catalog = _execution_approval_catalog()
    catalog["tasks"].append(dict(catalog["tasks"][0]))

    import pytest
    with pytest.raises(ValueError, match="missing or ambiguous"):
        apply_run_local_execution_approval(
            catalog,
            "/distributed-loop execute_task_id=review-coverage-gap-d899162953 confirm_execution=true reviewed=true",
            "OWNER",
        )
