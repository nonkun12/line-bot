from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOOP = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"
RECOVERY = ROOT / ".github" / "workflows" / "distributed-loop-auto-recovery.yml"


def test_policy_skipped_loop_dispatches_bounded_recovery_diagnosis():
    workflow = LOOP.read_text(encoding="utf-8")
    start = workflow.index("- name: Dispatch bounded Recovery AI for failed Loop")
    next_step = workflow.find("\n      - name:", start + 10)
    end = next_step if next_step >= 0 else len(workflow)
    step = workflow[start:end]
    assert "autonomous-loop-policy-admission.json" in step
    assert "ELIGIBLE_POLICY_DIAGNOSTIC" in step
    assert "execution_approval_blocked_no_task_ran" not in step
    assert '"POLICY_SKIPPED", "POLICY_BLOCKED"' in step
    assert "held_tasks_resumed" in step


def test_policy_skipped_recovery_records_review_reason_without_authority():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index('- name: Run one catalog-approved recovery attempt')
    end = workflow.index('- name: Publish recovery decision outputs', start)
    step = workflow[start:end]
    assert "autonomous-loop-policy-admission.json" in step
    assert "policy_admission_requires_human_review" in step
    assert '"diagnosis_mode": "READ_ONLY"' in step
    assert '"repair_authorized": False' in step
    assert '"execution_authorized": False' in step
    assert '"hold_clear_authorized": False' in step
    assert '"resume_authorized": False' in step
    assert '"merge_deploy_authorized": False' in step
