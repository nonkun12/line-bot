from scripts.rsi_improvement_cycle import build_improvement_cycle


def proposal():
    return {"recommendations": [
        {"code": "LONG_WORKFLOW_RUNTIME", "priority": "medium", "evidence": {"samples": 5, "median_seconds": 600}},
        {"code": "QUEUE_WAIT", "priority": "high", "evidence": {"samples": 5, "median_seconds": 300}},
        {"code": "REPEATED_FAILURE", "priority": "high", "evidence": {"fingerprints": [{"workflow_and_commit": "CI:abc", "failures": 3}]}},
    ]}


def gates():
    return {"tests_passed": True, "independent_review_passed": True, "rea_passed": True}


def test_rsi_plans_three_diverse_independent_lanes_in_parallel():
    result = build_improvement_cycle(proposal(), {}, {})
    assert result["stage"] == "PARALLEL_VERIFY"
    assert result["parallelism"] == 3
    assert {lane["lane"] for lane in result["parallel_lanes"]} == {
        "orchestration", "test_efficiency", "reliability_recovery"
    }
    assert all(lane["execution_status"] == "PLANNED_NOT_STARTED" for lane in result["parallel_lanes"])
    assert result["reinject_authorized"] is False


def test_rsi_requires_verification_and_independent_cross_review():
    planned = build_improvement_cycle(proposal(), {}, {})
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    result = build_improvement_cycle(proposal(), gates(), {}, cross_review_evidence=reviews)
    assert result["stage"] == "PROPOSE"
    assert result["cross_review_complete"] is True
    assert result["reinject_authorized"] is False


def test_rsi_requires_task_bound_approval_for_exact_proposal_batch():
    planned = build_improvement_cycle(proposal(), {}, {})
    ids = sorted(row["proposal_id"] for row in planned["parallel_lanes"])
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    approval = {"approved": True, "task_id": "rsi-cycle-42", "proposal_ids": ids}
    result = build_improvement_cycle(proposal(), gates(), approval, cross_review_evidence=reviews)
    assert result["stage"] == "REINJECT_READY"
    assert result["reinject_authorized"] is True
    assert result["patch_authorized"] is False
    assert result["dispatch_allowed"] is False
    assert result["merge_deploy_authorized"] is False


def test_rsi_rejects_stale_or_unbound_approval():
    planned = build_improvement_cycle(proposal(), {}, {})
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    result = build_improvement_cycle(
        proposal(), gates(), {"approved": True, "task_id": "rsi-cycle-42", "proposal_ids": ["stale"]},
        cross_review_evidence=reviews,
    )
    assert result["stage"] == "PROPOSE"
    assert result["reinject_authorized"] is False


def test_rsi_learns_from_rejected_or_ineffective_prior_proposals():
    baseline = build_improvement_cycle(proposal(), {}, {})
    rejected_id = baseline["parallel_lanes"][0]["proposal_id"]
    result = build_improvement_cycle(proposal(), {}, {}, [{"proposal_id": rejected_id, "outcome": "ineffective"}])
    assert result["rejected_prior_proposals"] == 1
    assert all(row["proposal_id"] != rejected_id for row in result["parallel_lanes"])


def test_rsi_does_not_invent_proposals_from_empty_or_unknown_evidence():
    result = build_improvement_cycle({"recommendations": [{"code": "UNKNOWN", "evidence": {}}]}, {}, {})
    assert result["stage"] == "OBSERVE"
    assert result["parallel_lanes"] == []
    assert result["reinject_authorized"] is False



def test_rsi_rejects_malformed_prior_cycle_history_instead_of_forgetting_it():
    import pytest

    malformed = [
        [{"proposal_id": "not-a-digest", "outcome": "rejected"}],
        [{"proposal_id": "a" * 64, "outcome": "unknown"}],
        ["invalid-record"],
    ]
    for history in malformed:
        with pytest.raises(ValueError, match="prior_cycle_record_invalid"):
            build_improvement_cycle(proposal(), {}, {}, prior_cycles=history)


def test_rsi_excludes_rejected_and_ineffective_prior_proposals():
    report = proposal()
    first = build_improvement_cycle(report, {}, {})
    rejected_id = first["parallel_lanes"][0]["proposal_id"]
    history = [{"proposal_id": rejected_id, "outcome": "rejected"}]
    next_cycle = build_improvement_cycle(report, {}, {}, prior_cycles=history)
    assert rejected_id not in {row["proposal_id"] for row in next_cycle["parallel_lanes"]}
    assert next_cycle["rejected_prior_proposals"] == 1



def test_repeated_blocked_gate_creates_dedicated_improvement_lane():
    report = {"recommendations": [{
        "code": "REPEATED_BLOCK", "priority": "high",
        "evidence": {"fingerprints": [{"workflow_and_commit": "admission:abc", "blocks": 3}]},
        "proposal": "Resolve repeated protected-gate blockers without bypassing them.",
        "guardrail": "Preserve fail-closed admission.",
    }]}
    result = build_improvement_cycle(report, {}, {})
    assert result["parallelism"] == 1
    assert result["parallel_lanes"][0]["lane"] == "admission_reliability"
    assert result["parallel_lanes"][0]["code"] == "REPEATED_BLOCK"
    assert result["dispatch_allowed"] is False



def test_rsi_approval_output_binds_exact_task_and_proposal_batch():
    planned = build_improvement_cycle(proposal(), {}, {})
    ids = sorted(row["proposal_id"] for row in planned["parallel_lanes"])
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    result = build_improvement_cycle(
        proposal(), gates(),
        {"approved": True, "task_id": "catalog-task-42", "proposal_ids": ids},
        cross_review_evidence=reviews,
    )
    assert result["stage"] == "REINJECT_READY"
    assert result["approval_task_id"] == "catalog-task-42"
    assert result["approved_proposal_ids"] == ids


def test_rsi_cli_without_prior_history_is_observation_only(tmp_path, monkeypatch):
    import json
    import sys
    from scripts.rsi_improvement_cycle import main

    report = tmp_path / "efficiency.json"
    output = tmp_path / "cycle.json"
    report.write_text(json.dumps({"recommendations": []}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "rsi_improvement_cycle.py",
        "--efficiency-report", str(report),
        "--output", str(output),
    ])
    assert main() == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["stage"] == "OBSERVE"
    assert result["reinject_authorized"] is False
    assert result["dispatch_allowed"] is False



def test_rsi_rejects_non_string_ids_in_task_bound_approval():
    planned = build_improvement_cycle(proposal(), {}, {})
    ids = sorted(row["proposal_id"] for row in planned["parallel_lanes"])
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    result = build_improvement_cycle(
        proposal(), gates(),
        {"approved": True, "task_id": "catalog-task-42", "proposal_ids": ids + [42]},
        cross_review_evidence=reviews,
    )
    assert result["stage"] == "PROPOSE"
    assert result["reinject_authorized"] is False



def test_rsi_owner_can_approve_exact_current_batch_without_copying_hashes():
    planned = build_improvement_cycle(proposal(), {}, {})
    reviews = [
        {"proposal_id": row["proposal_id"], "status": "PASSED",
         "reviewer_lanes": [reviewer for reviewer in ("orchestration", "test_efficiency", "reliability_recovery")
                            if reviewer != row["lane"]][:1]}
        for row in planned["parallel_lanes"]
    ]
    result = build_improvement_cycle(
        proposal(), gates(),
        {"approved": True, "task_id": "catalog-task-42", "proposal_ids": "ALL_CURRENT"},
        cross_review_evidence=reviews,
    )
    assert result["stage"] == "REINJECT_READY"
    assert result["approval_task_id"] == "catalog-task-42"
    assert result["approved_proposal_ids"] == sorted(
        row["proposal_id"] for row in planned["parallel_lanes"]
    )
