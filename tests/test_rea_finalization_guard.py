from __future__ import annotations

from scripts.rea_finalization_guard import evaluate_finalization_guard


def _clear_issue():
    return {
        "number": 1786,
        "title": "[CONTROL] Autonomous Loop Global HOLD",
        "state": "closed",
        "state_reason": "completed",
        "closed_at": "2026-12-03T00:00:00Z",
        "closed_by": {"login": "nonkun12"},
        "user": {"login": "nonkun12"},
        "body": "<!-- GLOBAL_HOLD_CONTROL: v1 -->",
    }


def test_finalization_guard_passes_only_with_inactive_stop_and_clear_global_hold():
    result = evaluate_finalization_guard(_clear_issue(), emergency_stop_active=False)

    assert result["allowed"] is True
    assert result["status"] == "PASS"
    assert result["global_hold_state"] == "CLEAR"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_finalization_guard_blocks_active_emergency_stop():
    result = evaluate_finalization_guard(_clear_issue(), emergency_stop_active=True)

    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "stop_or_global_hold_active_or_unverified"
    assert result["execution_authorized"] is False


def test_finalization_guard_blocks_active_global_hold():
    issue = {**_clear_issue(), "state": "open", "state_reason": None, "closed_at": None, "closed_by": None}
    result = evaluate_finalization_guard(issue, emergency_stop_active=False)

    assert result["status"] == "BLOCKED"
    assert result["global_hold_state"] == "HOLD"


def test_finalization_guard_blocks_unverifiable_global_hold_identity():
    issue = {**_clear_issue(), "closed_by": {"login": "someone-else"}}
    result = evaluate_finalization_guard(issue, emergency_stop_active=False)

    assert result["status"] == "BLOCKED"
    assert result["global_hold_state"] == "UNKNOWN_BLOCKED"


def test_finalization_guard_blocks_unknown_stop_state():
    result = evaluate_finalization_guard(_clear_issue(), emergency_stop_active=None)

    assert result["status"] == "BLOCKED"
    assert result["emergency_stop_active"] is None
