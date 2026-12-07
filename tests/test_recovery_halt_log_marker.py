from scripts.run_minimal_autonomous_loop import recovery_halt_log_marker


TASK_ID = "task-review-123"
FINGERPRINT = "a" * 64


def _result():
    return {
        "status": "FAIL",
        "recovery_ai": {
            "recorded": True,
            "status": "FAIL",
            "decision": {
                "action": "HOLD",
                "task_id": TASK_ID,
                "requires_human": True,
                "fingerprint": FINGERPRINT,
            },
        },
    }


def test_emits_exact_task_and_fingerprint_marker_for_persisted_hold():
    assert recovery_halt_log_marker(TASK_ID, _result()) == (
        f"MINIMAL_LOOP:HALT task={TASK_ID} fingerprint={FINGERPRINT}"
    )


def test_does_not_emit_marker_without_recorded_human_hold():
    result = _result()
    result["recovery_ai"]["recorded"] = False
    assert recovery_halt_log_marker(TASK_ID, result) is None


def test_does_not_emit_marker_for_other_task_or_invalid_fingerprint():
    result = _result()
    result["recovery_ai"]["decision"]["task_id"] = "other-task"
    assert recovery_halt_log_marker(TASK_ID, result) is None
    result = _result()
    result["recovery_ai"]["decision"]["fingerprint"] = "invalid"
    assert recovery_halt_log_marker(TASK_ID, result) is None


def test_does_not_emit_marker_for_non_failure_outcomes():
    result = _result()
    result["status"] = "PASS"
    assert recovery_halt_log_marker(TASK_ID, result) is None
