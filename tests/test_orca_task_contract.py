from __future__ import annotations

import copy
import hashlib

import pytest

from scripts.orca_task_contract import (
    TaskContractError,
    contract_digest,
    plan_ready_tasks,
    validate_task_contract,
    validate_task_graph,
)


def contract(task_id="task.alpha", *, paths=None, deps=None, role="builder", risk="low"):
    row = {
        "schema_version": 1,
        "task_id": task_id,
        "logical_task_id": task_id,
        "goal": "Implement one bounded, testable change",
        "role": role,
        "base_sha": "a" * 40,
        "allowed_paths": paths if paths is not None else ["scripts/example.py"],
        "read_only_paths": [],
        "depends_on": deps or [],
        "acceptance_criteria": ["targeted tests pass"],
        "test_commands": ["python -m pytest tests/test_example.py -q"],
        "risk_class": risk,
        "approval_policy": {"required": True, "scope": "task_and_base_sha"},
        "deadline_seconds": 900,
        "contract_sha256": "",
    }
    row["contract_sha256"] = contract_digest(row)
    return row


def test_contract_accepts_canonical_complete_builder_contract():
    row = contract()
    assert validate_task_contract(row)["task_id"] == "task.alpha"


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda r: r.update(base_sha="A" * 40), "base_sha_invalid"),
    (lambda r: r.update(allowed_paths=["../secrets.env"]), "path_not_normalized"),
    (lambda r: r.update(allowed_paths=["scripts/a.py"], read_only_paths=["scripts/a.py"]), "path_scope_overlap"),
    (lambda r: r.update(deadline_seconds=True), "deadline_seconds_invalid"),
    (lambda r: r.update(role="explorer"), "non_builder_must_be_read_only"),
    (lambda r: r.update(contract_sha256="0" * 64), "contract_digest_mismatch"),
])
def test_invalid_contracts_fail_closed(mutate, reason):
    row = contract()
    mutate(row)
    with pytest.raises(TaskContractError, match=reason):
        validate_task_contract(row)


def test_graph_rejects_unknown_dependency_and_cycle():
    a = contract("task.alpha", deps=["task.bravo"])
    b = contract("task.bravo", deps=["task.alpha"])
    with pytest.raises(TaskContractError, match="dependency_cycle"):
        validate_task_graph([a, b])
    a = contract("task.alpha", deps=["task.missing"])
    with pytest.raises(TaskContractError, match="dependency_unknown"):
        validate_task_graph([a])


def test_planner_is_deterministic_and_avoids_parent_child_path_conflicts():
    a = contract("task.alpha", paths=["src/shared"])
    b = contract("task.bravo", paths=["src/shared/module.py"])
    c = contract("task.charlie", paths=["tests/test_one.py"], risk="medium")
    first = plan_ready_tasks([b, c, a])
    second = plan_ready_tasks([a, b, c])
    assert [item["task_id"] for item in first] == [item["task_id"] for item in second]
    assert len(first) == 2
    assert {item["task_id"] for item in first} == {"task.alpha", "task.charlie"}


def test_planner_waits_for_dependencies_to_be_verified():
    parent = contract("task.parent")
    child = contract("task.child", paths=["tests/child.py"], deps=["task.parent"])
    assert plan_ready_tasks([parent, child]) == [parent]
    assert [row["task_id"] for row in plan_ready_tasks(
        [parent, child], verified_task_ids={"task.parent"}
    )] == ["task.child"]


def test_planner_rejects_unknown_verified_task_and_worker_limit():
    row = contract()
    with pytest.raises(TaskContractError, match="verified_task_unknown"):
        plan_ready_tasks([row], verified_task_ids={"task.unknown"})
    with pytest.raises(TaskContractError, match="max_workers_invalid"):
        plan_ready_tasks([row], max_workers=4)
