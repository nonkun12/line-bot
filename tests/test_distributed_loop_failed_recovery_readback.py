from pathlib import Path


WORKFLOW = Path(".github/workflows/distributed-autonomous-loop.yml")


def test_failed_hold_readback_is_promoted_after_verification():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    persist_start = workflow.index("      - name: Persist failed task Recovery AI HOLD only")
    persist_end = workflow.index("      - name: Advisory Creator-Critic review", persist_start)
    persist_step = workflow[persist_start:persist_end]

    verify = persist_step.index("--verify-only")
    promote = persist_step.index(
        "cp /tmp/recovery-ai-failure-readback.json /tmp/recovery-ai-state-readback.json"
    )
    assert verify < promote


def test_candidate_pool_consumes_the_promoted_readback_path():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    candidate_start = workflow.index("      - name: Build review-only self-improvement candidate pool")
    candidate_end = workflow.index("      - name: Upload review-only self-improvement candidates", candidate_start)
    candidate_step = workflow[candidate_start:candidate_end]

    assert "/tmp/recovery-ai-state-readback.json" in candidate_step


def test_failed_hold_persistence_requires_explicit_job_execution_opt_in():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    persist_start = workflow.index("      - name: Persist failed task Recovery AI HOLD only")
    persist_end = workflow.index("      - name: Advisory Creator-Critic review", persist_start)
    persist_step = workflow[persist_start:persist_end]

    opt_in_guard = persist_step.index('if [ "${AUTONOMOUS_LOOP_EXECUTION_ENABLED:-false}" != "true" ]; then')
    helper_call = persist_step.index("python -m scripts.persist_recovery_failure_hold")
    assert opt_in_guard < helper_call
    assert 'AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || \'false\' }}' in workflow


def test_failed_hold_persistence_explicitly_skips_when_execution_is_disabled():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    persist_start = workflow.index("      - name: Persist failed task Recovery AI HOLD only")
    persist_end = workflow.index("      - name: Advisory Creator-Critic review", persist_start)
    persist_step = workflow[persist_start:persist_end]

    guard = persist_step[persist_step.index("if [ \"${AUTONOMOUS_LOOP_EXECUTION_ENABLED") :]
    assert 'echo "Execution opt-in is disabled;' in guard
    assert "exit 0" in guard
