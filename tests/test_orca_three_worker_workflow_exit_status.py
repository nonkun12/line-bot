from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import orca_multi_lease_goal_runtime_adapter as adapter


@pytest.mark.parametrize("status", ["FAILED", "HOLD", "UNKNOWN"])
def test_adapter_main_returns_81_and_persists_three_nonpassing_workers(
    tmp_path, monkeypatch, status
):
    result = {
        "status": "REVIEW_REQUIRED",
        "claimed": 3,
        "workers": {
            f"task-{index}": {
                "status": status,
                "lease_id": f"lease-{index}",
                "failure_reason_code": "worker_failure_receipt",
            }
            for index in range(1, 4)
        },
    }
    output = tmp_path / "worker-results.json"
    monkeypatch.setenv("ORCA_MULTI_LEASE_RESULTS_PATH", str(output))
    monkeypatch.setattr(adapter, "run_three_workers", lambda: result)

    assert adapter.main() == 81
    persisted = json.loads(output.read_text(encoding="utf-8"))
    assert persisted == result


def test_workflow_executes_adapter_and_does_not_swallow_its_exit_status():
    workflow = Path(
        ".github/workflows/orca-three-worker-goal-runtime.yml"
    ).read_text(encoding="utf-8")
    marker = "- name: Claim and execute exactly three signed tasks in isolated workers"
    start = workflow.index(marker)
    next_step = workflow.find("\n      - name:", start + len(marker))
    execute_step = workflow[start: next_step if next_step >= 0 else len(workflow)]

    assert "id: execute" in execute_step
    assert "run: python scripts/orca_multi_lease_goal_runtime_adapter.py" in execute_step
    assert "continue-on-error: true" not in execute_step
    assert "continue-on-error: ${{ true }}" not in execute_step


def test_workflow_summary_fails_closed_for_missing_or_invalid_worker_results():
    workflow = Path(
        ".github/workflows/orca-three-worker-goal-runtime.yml"
    ).read_text(encoding="utf-8")
    marker = "- name: Publish bounded worker and Recovery AI / REA result summary"
    start = workflow.index(marker)
    summary = workflow[start:]

    assert 'path = Path("/tmp/orca-multi-lease-results.json")' in summary
    assert 'len(workers) == 3' in summary
    assert 'data.get("claimed") == 3' in summary
    assert '"REVIEW_PENDING", "PATCH_PENDING_REA", "PROVISIONAL_PENDING_REA"' in summary
    assert 'raise SystemExit(81)' in summary
