from scripts.efficiency_ai import analyze_efficiency


def test_detects_queue_and_runtime_bottlenecks_without_authorizing_mutation():
    runs = []
    for index in range(4):
        runs.append({
            "name": "CI",
            "created_at": f"2026-12-20T10:0{index}:00Z",
            "run_started_at": f"2026-12-20T10:1{index}:00Z",
            "updated_at": f"2026-12-20T10:2{index}:00Z",
            "status": "completed",
            "conclusion": "success",
            "head_sha": f"{index:040x}",
        })
    report = analyze_efficiency({"workflow_runs": runs})
    codes = {item["code"] for item in report["recommendations"]}
    assert report["status"] == "ANALYZED"
    assert "QUEUE_WAIT" in codes
    assert "LONG_WORKFLOW_RUNTIME" in codes
    assert report["patch_authorized"] is False
    assert report["dispatch_allowed"] is False
    assert report["merge_deploy_authorized"] is False


def test_detects_repeated_failure_on_same_workflow_and_commit():
    runs = [
        {"name": "CI", "status": "completed", "conclusion": "failure", "head_sha": "a" * 40},
        {"name": "CI", "status": "completed", "conclusion": "failure", "head_sha": "a" * 40},
    ]
    report = analyze_efficiency({"workflow_runs": runs})
    assert any(item["code"] == "REPEATED_FAILURE" for item in report["recommendations"])


def test_empty_or_invalid_history_is_fail_closed():
    report = analyze_efficiency({"workflow_runs": []})
    assert report["status"] == "INSUFFICIENT_DATA"
    assert report["patch_authorized"] is False
    assert report["dispatch_allowed"] is False


def test_pagination_shape_is_supported_and_bounded():
    report = analyze_efficiency([{"workflow_runs": [{"name": "unit", "status": "queued"}]}])
    assert report["sampled_runs"] == 1



def test_reports_repeated_blocked_gate_separately_from_task_failures():
    runs = [
        {"name": "Protected admission", "status": "completed", "conclusion": "action_required", "head_sha": "b" * 40},
        {"name": "Protected admission", "status": "completed", "conclusion": "action_required", "head_sha": "b" * 40},
        {"name": "Unit tests", "status": "completed", "conclusion": "failure", "head_sha": "c" * 40},
    ]
    report = analyze_efficiency({"workflow_runs": runs})
    recommendations = {item["code"]: item for item in report["recommendations"]}
    assert "REPEATED_BLOCK" in recommendations
    assert "REPEATED_FAILURE" not in recommendations
    assert report["outcome_counts"]["action_required"] == 2
    assert report["outcome_counts"]["failure"] == 1
    assert report["patch_authorized"] is False
    assert report["dispatch_allowed"] is False



def test_waiting_environment_is_counted_as_blocked_not_failure():
    runs = [
        {"name": "Protected environment", "status": "waiting", "conclusion": None, "head_sha": "d" * 40},
        {"name": "Protected environment", "status": "waiting", "conclusion": None, "head_sha": "d" * 40},
    ]
    report = analyze_efficiency({"workflow_runs": runs})
    assert report["outcome_counts"]["BLOCKED_WAITING"] == 2
    assert any(item["code"] == "REPEATED_BLOCK" for item in report["recommendations"])
    assert not any(item["code"] == "REPEATED_FAILURE" for item in report["recommendations"])
