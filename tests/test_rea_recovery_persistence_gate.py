from pathlib import Path


def test_recovery_ai_export_waits_for_independent_rea_finalization():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    marker = "      - name: Persist Recovery AI durable state\n"
    assert workflow.count(marker) == 1
    step = workflow.split(marker, 1)[1].split("\n      - name:", 1)[0]

    condition = next(
        (line.strip() for line in step.splitlines() if line.strip().startswith("if:")),
        "",
    )
    assert "steps.run_task.conclusion != 'skipped'" in condition
    assert "env.TRIGGER_MODE != 'normal'" in condition
    assert "steps.publish_rea_candidate.outputs.published == 'true'" in condition
    assert "steps.wait_rea_verification.outcome == 'success'" in condition
    assert "steps.rea_finalization_guard.outcome == 'success'" in condition
    assert "steps.reconcile_rea_task.outcome == 'success'" in condition


def test_normal_run_does_not_export_recovery_ai_when_candidate_or_verifier_is_missing():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    marker = "      - name: Persist Recovery AI durable state\n"
    step = workflow.split(marker, 1)[1].split("\n      - name:", 1)[0]
    condition = next(
        (line.strip() for line in step.splitlines() if line.strip().startswith("if:")),
        "",
    )

    # The normal-mode branch is conjunctive: every stage must succeed.
    assert "env.TRIGGER_MODE != 'normal' || (" in condition
    assert "steps.publish_rea_candidate.outputs.published == 'true' &&" in condition
    assert "steps.wait_rea_verification.outcome == 'success' &&" in condition
    assert "steps.rea_finalization_guard.outcome == 'success' &&" in condition
    assert "steps.reconcile_rea_task.outcome == 'success'))" in condition


def test_failed_task_has_separate_exact_evidence_recovery_hold_persistence():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    marker = "      - name: Persist failed task Recovery AI HOLD only\\n"
    assert workflow.count(marker) == 1
    step = workflow.split(marker, 1)[1].split("\\n      - name:", 1)[0]
    condition = next(
        (line.strip() for line in step.splitlines() if line.strip().startswith("if:")),
        "",
    )
    assert "always()" in condition
    assert "!cancelled()" in condition
    assert "steps.run_task.conclusion == 'failure'" in condition
    assert "steps.persist_recovery_ai.conclusion == 'skipped'" in condition
    assert "persist_recovery_failure_hold" in step
    assert "--verify-only" in step
    assert "recovery-ai-state.json" in step
    assert "minimal-autonomous-loop.jsonl" in step
