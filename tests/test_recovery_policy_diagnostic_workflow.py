from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOOP = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"
RECOVERY = ROOT / ".github" / "workflows" / "distributed-loop-auto-recovery.yml"


def test_policy_skipped_loop_dispatches_read_only_diagnosis_only():
    workflow = LOOP.read_text(encoding="utf-8")
    start = workflow.index("- name: Dispatch bounded Recovery AI for failed Loop")
    next_step = workflow.find("\n      - name:", start + 10)
    end = next_step if next_step >= 0 else len(workflow)
    step = workflow[start:end]
    assert "autonomous-loop-policy-admission.json" in step
    assert "ELIGIBLE_POLICY_DIAGNOSTIC" in step
    assert 'if [ "$decision" != "ELIGIBLE" ] && [ "$decision" != "ELIGIBLE_MULTI_LEASE" ] && [ "$decision" != "ELIGIBLE_POLICY_DIAGNOSTIC" ]; then' in step
    assert "no validated recovery evidence" in step
    assert "execution_approval_blocked_no_task_ran" not in step
    assert '"POLICY_SKIPPED", "POLICY_BLOCKED"' in step
    assert "candidate_id_valid" in step
    assert "candidate_id is None" in step
    assert "held_tasks_resumed" in step
    assert 'policy.get("execution_queue_cleared") is not False' in step
    assert 'policy.get("durable_state_modified") is not False' in step
    assert 'policy.get("persistent_catalog_modified") is not False' in step


def test_sandbox_not_provisioned_is_reported_as_blocked_reason():
    workflow = LOOP.read_text(encoding="utf-8")
    start = workflow.index("sandbox_blocked = (")
    end = workflow.index("            )", start) + len("            )")
    block = workflow[start:end]
    assert 'policy.get("status") == "POLICY_SKIPPED"' in block
    assert 'policy.get("reason") == "sandbox_not_provisioned"' in block
    assert 'policy.get("execution_queue_cleared") is False' in block
    assert 'policy.get("durable_state_modified") is False' in block
    assert 'policy.get("persistent_catalog_modified") is False' in block
    assert 'policy.get("held_tasks_resumed") is False' in block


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


def test_recovery_binds_dispatch_and_diagnostic_to_exact_source_attempt():
    loop = LOOP.read_text(encoding="utf-8")
    recovery = RECOVERY.read_text(encoding="utf-8")
    assert '-f source_run_attempt="$GITHUB_RUN_ATTEMPT"' in loop
    assert 'source_run_attempt:' in recovery
    assert 'str(run_attempt) != expected_attempt' in recovery
    assert 'diagnostic.get("source_run_attempt") != int(os.environ["SOURCE_RUN_ATTEMPT"])' in recovery
    assert 'minimal-autonomous-loop-${{ steps.source_identity.outputs.source_run_id }}-${{ steps.source_identity.outputs.source_run_attempt }}' in recovery


def test_only_approved_recovery_decisions_can_dispatch():
    workflow = LOOP.read_text(encoding="utf-8")
    start = workflow.index("- name: Dispatch bounded Recovery AI for failed Loop")
    next_step = workflow.find("\n      - name:", start + 10)
    step = workflow[start:next_step if next_step >= 0 else len(workflow)]
    assert 'if [ "$decision" != "ELIGIBLE" ] && [ "$decision" != "ELIGIBLE_MULTI_LEASE" ] && [ "$decision" != "ELIGIBLE_POLICY_DIAGNOSTIC" ]; then' in step
    assert 'gh workflow run distributed-loop-auto-recovery.yml' in step
    assert 'ELIGIBLE_PRE_TASK_DISCOVERY" ] &&' not in step
    assert 'ELIGIBLE_POLICY_DIAGNOSTIC" ]; then' in step
