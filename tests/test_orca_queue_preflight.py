from __future__ import annotations

from scripts.orca_queue_preflight import inspect_queue_state


def test_signed_queue_preflight_reports_ready_without_claiming():
    result = inspect_queue_state({
        "revision": 7,
        "tasks": [
            {"task_id": "approved-test-task", "status": "queued", "approval": {"approval_id": "a1"}},
            {"task_id": "old-task", "status": "failed"},
        ],
    })

    assert result["status"] == "READY"
    assert result["queued_task_count"] == 1
    assert result["queue_revision"] == 7
    assert result["execution_authorized"] is False
    assert result["claim_performed"] is False
    assert result["queue_modified"] is False


def test_signed_queue_preflight_reports_no_task_for_exhausted_queue():
    result = inspect_queue_state({
        "revision": 12,
        "tasks": [
            {"task_id": "failed-one", "status": "failed"},
            {"task_id": "review-one", "status": "review_pending"},
        ],
    })

    assert result["status"] == "NO_TASK"
    assert result["reason"] == "signed_orca_queue_empty"
    assert result["queued_task_count"] == 0
    assert result["execution_authorized"] is False
    assert result["claim_performed"] is False
    assert result["queue_modified"] is False
