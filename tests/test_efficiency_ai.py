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
