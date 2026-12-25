import copy
import pytest

from scripts.orca_multi_lease_recovery import (
    PARENT_TASK_IDS, RecoveryReadmissionError, build_recovery_child_catalog,
)
from scripts.orca_multi_lease_queue import new_state


def _state():
    state = new_state()
    for index, task_id in enumerate(PARENT_TASK_IDS):
        lease_id = f"{index + 1:064x}"
        digest = f"{index + 11:064x}"
        state["tasks"].append({
            "task_id": task_id, "base_sha": "a" * 40,
            "allowed_paths": [f"tests/test_{index}.py"],
            "instruction_sha256": "b" * 64, "status": "failed",
            "attempts": 1, "max_attempts": 1, "active_lease_id": None,
            "approval": {"approval_id": f"old-{index}"},
        })
        state["results"].append({
            "lease_id": lease_id, "task_id": task_id, "owner": f"worker-{index}",
            "run_id": f"old-run:{index}", "base_sha": "a" * 40,
            "status": "failed", "attempt": 1, "evidence_sha256": digest,
            "recorded_at": "2026-12-25T00:00:00Z",
            "recovery_ai_hold": {
                "decision": "HOLD", "reason_code": "worker_failure_receipt",
                "fingerprint": digest, "requires_human": True,
                "retry_authorized": False, "resume_authorized": False,
                "hold_clear_authorized": False, "execution_authorized": False,
                "patch_authorized": False, "merge_deploy_authorized": False,
            },
        })
    return state


def _catalog():
    return {"version": 1, "tasks": [{
        "id": task_id, "execution_approved": True,
        "instruction": f"Add a regression test for {task_id}",
        "allowed_paths": [f"tests/{index}.py"],
    } for index, task_id in enumerate(PARENT_TASK_IDS)]}


def test_builds_three_fresh_child_ids_with_exact_immutable_hold_lineage():
    state = _state()
    before = copy.deepcopy(state)
    catalog = _catalog()
    updated, children = build_recovery_child_catalog(
        state=state, catalog=catalog, run_id="51699999999",
    )
    assert len(children) == 3
    assert {row["parent_task_id"] for row in children} == set(PARENT_TASK_IDS)
    assert all(row["task_id"] == row["parent_task_id"] + "-r51699999999"
               for row in children)
    assert len({row["source_lease_id"] for row in children}) == 3
    assert len({row["source_evidence_sha256"] for row in children}) == 3
    assert len(updated["tasks"]) == 6
    assert state == before
    assert all(row["recovery_requires_human_approval"] is True
               for row in updated["tasks"][3:])


@pytest.mark.parametrize("mutation", [
    lambda hold: hold.update(retry_authorized=True),
    lambda hold: hold.update(requires_human=False),
    lambda hold: hold.update(fingerprint="0" * 64),
])
def test_rejects_recovery_receipt_without_valid_human_hold(mutation):
    state = _state()
    mutation(state["results"][0]["recovery_ai_hold"])
    with pytest.raises(RecoveryReadmissionError):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000000")


def test_rejects_nonfailed_parent_and_duplicate_child_id():
    state = _state()
    state["tasks"][1]["status"] = "queued"
    with pytest.raises(RecoveryReadmissionError, match="parent_not_terminal_failed"):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000001")
    state = _state()
    state["tasks"].append({
        "task_id": PARENT_TASK_IDS[0] + "-r51700000002",
        "base_sha": "a" * 40, "allowed_paths": ["tests/child.py"],
        "instruction_sha256": "c" * 64, "status": "failed",
        "attempts": 1, "max_attempts": 1, "active_lease_id": None,
    })
    with pytest.raises(RecoveryReadmissionError, match="child_task_id_already_exists"):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000002")
