from pathlib import Path


WORKFLOW = Path(".github/workflows/distributed-autonomous-loop.yml")


def _persist_step():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Persist failed task Recovery AI HOLD only")
    end = workflow.index("      - name: Advisory Creator-Critic review", start)
    return workflow, workflow[start:end]


def test_failed_hold_readback_is_promoted_after_verification():
    _, persist_step = _persist_step()
    verify = persist_step.index("--verify-only")
    promote = persist_step.index(
        "cp /tmp/recovery-ai-failure-readback.json /tmp/recovery-ai-state-readback.json"
    )
    assert verify < promote


def test_candidate_pool_consumes_the_promoted_readback_path():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Build review-only self-improvement candidate pool")
    end = workflow.index("      - name: Upload review-only self-improvement candidates", start)
    assert "/tmp/recovery-ai-state-readback.json" in workflow[start:end]


def test_failure_hold_persistence_uses_task_bound_approval_not_job_wide_opt_in():
    workflow, persist_step = _persist_step()
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED" not in persist_step
    assert "python -m scripts.persist_recovery_failure_hold" in persist_step
    assert "execution_approval" in Path("scripts/persist_recovery_failure_hold.py").read_text(encoding="utf-8")
    # Keep the global default fail-closed; it is not a substitute for task approval.
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in workflow


def test_preexecution_blocked_and_not_run_are_skipped_before_persistence():
    _, persist_step = _persist_step()
    assert 'all(row.get("status") in {"BLOCKED", "NOT_RUN"} for row in rows)' in persist_step
    assert 'elif len(rows) == 1 and rows[0].get("status") == "FAIL"' in persist_step
    assert 'print("SKIP")' in persist_step
    assert "ambiguous or mixed task result evidence; refusing HOLD persistence" in persist_step


def test_exact_failure_only_then_persist_and_read_back():
    _, persist_step = _persist_step()
    classify = persist_step.index("persistence_kind=")
    helper = persist_step.index("python -m scripts.persist_recovery_failure_hold")
    readback = persist_step.index("--verify-only", helper)
    assert classify < helper < readback

    multi_helper = persist_step.index("python -m scripts.persist_multi_lease_failure_hold")
    multi_readback = persist_step.index("--verify-only", multi_helper)
    assert multi_helper < multi_readback
