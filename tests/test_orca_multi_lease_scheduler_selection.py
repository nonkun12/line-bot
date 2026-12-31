from datetime import datetime, timezone, timedelta

from scripts.orca_multi_lease_scheduler_selection import select_three_task_ids
from scripts.orca_multi_lease_recovery import PARENT_TASK_IDS


def _state(base_sha="a" * 40, *, task_ids=None, global_hold=False, emergency_stop=False):
    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    rows = []
    for task_id in task_ids or PARENT_TASK_IDS:
        rows.append({
            "task_id": task_id,
            "base_sha": base_sha,
            "status": "queued",
            "approval": {
                "task_id": task_id,
                "base_sha": base_sha,
                "approval_id": "approval-" + task_id,
                "key_id": "owner-key",
                "signature": "signed-payload",
                "expires_at": expires,
            },
        })
    return {"global_hold": global_hold, "emergency_stop": emergency_stop, "tasks": rows}


def test_selects_exact_three_current_sha_signed_tasks_read_only():
    state = _state()
    selected = select_three_task_ids(state, base_sha="a" * 40)
    assert selected is not None
    assert set(selected) == set(PARENT_TASK_IDS)
    assert len(selected) == 3
    assert all(row["status"] == "queued" for row in state["tasks"])


def test_rejects_stale_sha_partial_batch_and_active_hold():
    assert select_three_task_ids(_state("b" * 40), base_sha="a" * 40) is None
    assert select_three_task_ids(_state(task_ids=PARENT_TASK_IDS[:2]), base_sha="a" * 40) is None
    assert select_three_task_ids(_state(global_hold=True), base_sha="a" * 40) is None
    assert select_three_task_ids(_state(emergency_stop=True), base_sha="a" * 40) is None


def test_rejects_expired_or_mismatched_approval():
    state = _state()
    state["tasks"][0]["approval"]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()
    assert select_three_task_ids(state, base_sha="a" * 40) is None
    state = _state()
    state["tasks"][0]["approval"]["base_sha"] = "b" * 40
    assert select_three_task_ids(state, base_sha="a" * 40) is None


def test_rejects_ambiguous_multiple_complete_batches():
    state = _state()
    duplicate = _state()
    for row in duplicate["tasks"]:
        row["task_id"] += "-duplicate"
        row["approval"]["task_id"] = row["task_id"]
        row["approval"]["approval_id"] += "-duplicate"
    state["tasks"].extend(duplicate["tasks"])
    assert select_three_task_ids(state, base_sha="a" * 40) is None
