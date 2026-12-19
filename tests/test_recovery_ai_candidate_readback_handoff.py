from pathlib import Path


WORKFLOW = Path(".github/workflows/distributed-autonomous-loop.yml")


def test_failed_hold_readback_is_promoted_only_after_verification():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    persist_start = workflow.index("      - name: Persist failed task Recovery AI evidence with Orca receipt")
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
