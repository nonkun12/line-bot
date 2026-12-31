from pathlib import Path


def test_recovery_cycle_reenters_only_through_three_worker_root_scheduler():
    workflow = Path(".github/workflows/rea-recovery-cycle.yml").read_text(encoding="utf-8")
    dispatch = workflow.split(
        "name: Dispatch one fresh Distributed Loop after verified fix", 1
    )[1]

    assert "gh workflow run distributed-loop-v3-30m-scheduler.yml" in dispatch
    assert "gh workflow run distributed-autonomous-loop.yml" not in dispatch
    assert "max_tasks=1" not in dispatch
    assert "No one-worker fallback" in dispatch
    assert "exact, current-SHA signed three-worker batch" in dispatch
    assert "HOLD" in dispatch
