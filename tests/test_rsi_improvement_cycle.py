from scripts.rsi_improvement_cycle import build_improvement_cycle


def proposal():
    return {"recommendations": [
        {"code": "LONG_WORKFLOW_RUNTIME", "priority": "medium", "evidence": {"samples": 5, "median_seconds": 600}},
        {"code": "QUEUE_WAIT", "priority": "high", "evidence": {"samples": 5, "median_seconds": 300}},
    ]}


def test_rsi_selects_highest_priority_and_waits_for_verification():
    result = build_improvement_cycle(proposal(), {}, {})
    assert result["stage"] == "VERIFY"
    assert result["selected_proposal"]["code"] == "QUEUE_WAIT"
    assert result["reinject_authorized"] is False


def test_rsi_requires_explicit_approval_even_after_all_verification_gates():
    gates = {"tests_passed": True, "independent_review_passed": True, "rea_passed": True}
    result = build_improvement_cycle(proposal(), gates, {})
    assert result["stage"] == "PROPOSE"
    assert result["reinject_authorized"] is False


def test_rsi_reinject_ready_requires_all_gates_and_task_approval():
    gates = {"tests_passed": True, "independent_review_passed": True, "rea_passed": True, "approval_present": True}
    result = build_improvement_cycle(proposal(), gates, {"approved": True})
    assert result["stage"] == "REINJECT_READY"
    assert result["reinject_authorized"] is True
    assert result["patch_authorized"] is False
    assert result["dispatch_allowed"] is False
    assert result["merge_deploy_authorized"] is False


def test_rsi_does_not_invent_a_proposal_from_empty_evidence():
    result = build_improvement_cycle({"recommendations": []}, {}, {})
    assert result["stage"] == "OBSERVE"
    assert result["selected_proposal"] is None
    assert result["reinject_authorized"] is False
