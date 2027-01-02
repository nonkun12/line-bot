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


def test_exact_pre_task_sandbox_block_dispatches_recovery_even_with_blocked_result_row():
    workflow = LOOP.read_text(encoding="utf-8")
    start = workflow.index("# A sandbox admission block is pre-task infrastructure evidence")
    result_parse = workflow.index('lines = [line for line in Path("/tmp/minimal-autonomous-loop.jsonl")', start)
    block = workflow[start:result_parse]
    assert "sandbox_not_provisioned" in block
    assert 'policy.get("status") != "POLICY_SKIPPED"' in block
    assert 'policy.get("execution_queue_cleared") is not False' in block
    assert 'policy.get("durable_state_modified") is not False' in block
    assert 'policy.get("persistent_catalog_modified") is not False' in block
    assert 'policy.get("held_tasks_resumed") is not False' in block
    assert 'print("ELIGIBLE_POLICY_DIAGNOSTIC")' in block


def test_sandbox_auto_recovery_reprovisions_only_and_never_resumes_task():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("- name: Re-provision and verify sandbox after exact pre-task block")
    end = workflow.index("- name: Start and verify provider-free Gemma 4 E2B repair runtime", start)
    block = workflow[start:end]
    assert "steps.safety.outputs.proceed == 'true'" in block
    assert "steps.retry_admission.outputs.authorized != 'true'" in block
    assert "steps.policy_diagnosis.outcome == 'success'" in block
    assert "policy_admission_sandbox_not_provisioned" in block
    assert "apparmor-profiles apparmor-utils bubblewrap iproute2 util-linux" in block
    assert "bwrap-userns-restrict" in block
    assert "apparmor_parser -r" in block
    assert "autonomous_worker_sandbox_probe.py" in block
    assert "ENVIRONMENT_RECOVERED_REVIEW_REQUIRED" in block
    assert '"execution_authorized": False' in block
    assert '"hold_clear_authorized": False' in block
    assert '"resume_authorized": False' in block
    assert '"merge_deploy_authorized": False' in block
    assert "gh workflow run" not in block
    assert "resume_task_id" not in block


def test_recovery_decision_accepts_environment_recovered_review_required():
    workflow = RECOVERY.read_text(encoding="utf-8")
    assert '"ENVIRONMENT_RECOVERED_REVIEW_REQUIRED"' in workflow
    assert "steps.sandbox_recovery.outcome == 'success'" in workflow
    assert 'summary.write("- Sandbox probe: "' in workflow


def test_recovery_executes_trusted_workflow_revision_not_historical_source_sha():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("- name: Checkout the trusted Recovery AI control-plane revision")
    end = workflow.index("- name: Download source Loop evidence", start)
    checkout = workflow[start:end]
    assert "ref: ${{ github.workflow_sha }}" in checkout
    assert "steps.source_identity.outputs.source_sha" not in checkout
    assert "persist-credentials: false" in checkout
    # Historical source identity remains available for provenance validation.
    assert "SOURCE_SHA: ${{ steps.source_identity.outputs.source_sha }}" in workflow


def test_expired_multi_lease_pre_execution_hold_cannot_enter_single_task_repair():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("- name: Admit exact single-task REPAIR_ONCE or hold multi-lease retry")
    end = workflow.index("- name:", start + 10)
    admission = workflow[start:end]
    assert 'bridge_status" = "PRE_EXECUTION_BLOCKED' in admission
    assert "multi_lease_pre_execution_hold_requires_signed_admission" in admission
    assert 'authorized=false' in admission
    assert 'bridge_status" != "NOT_PRESENT"' in admission


def test_recovery_handoff_has_single_worker_fallback_when_multi_lease_evidence_is_absent():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github" / "workflows" / "distributed-loop-auto-recovery.yml").read_text(encoding="utf-8")
    start = workflow.index("- name: Validate single-worker or multi-lease Recovery AI diagnosis handoff (read-only)")
    end = workflow.index("- name: Admit exact single-task REPAIR_ONCE", start)
    handoff = workflow[start:end]
    assert 'single_path = root / "minimal-autonomous-loop.jsonl"' in handoff
    assert 'row.get("status") not in {"FAIL", "TIMEOUT"}' in handoff
    assert "build_single_worker_root_cause_repair_plan" in handoff
    assert '"SINGLE_WORKER_DIAGNOSIS_READY"' in handoff
    assert 'hold("multi_lease_evidence_missing")' not in handoff
    assert '"repair_authorized": False' in handoff
    assert '"patch_authorized": False' in handoff
    assert '"hold_clear_authorized": False' in handoff
    assert '"merge_deploy_authorized": False' in handoff

def test_terminal_loop_failures_all_dispatch_bounded_recovery_without_expanding_authority():
    recovery = RECOVERY.read_text(encoding="utf-8")
    post = (ROOT / ".github" / "workflows" / "post-repair-loop-rerun.yml").read_text(encoding="utf-8")
    assert 'run.get("conclusion") not in {"failure", "timed_out", "cancelled"}' in recovery
    assert 'conclusion" != "timed_out"' in recovery
    assert 'conclusion" != "cancelled"' in recovery
    assert 'SOURCE_LOOP_COMPLETED=$conclusion' in recovery
    assert 'child_conclusion" == "timed_out"' in post
    assert 'child_conclusion" == "cancelled"' in post
    assert "This dispatch does not grant execution, patch, HOLD-clear, merge, or deploy authority." in post
    assert '"repair_authorized": False' in recovery
    assert '"hold_clear_authorized": False' in recovery
    assert '"merge_deploy_authorized": False' in recovery


def test_policy_skipped_parent_handoff_is_not_misreported_as_missing_task_failure():
    # Policy-only source runs did not execute a task; do not enter failure retry admission.
    assert "if: steps.diagnosis_handoff.outputs.status != 'POLICY_DIAGNOSTIC_READY'" in RECOVERY.read_text(encoding="utf-8")
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("- name: Validate single-worker or multi-lease Recovery AI diagnosis handoff (read-only)")
    end = workflow.index("- name: Admit exact single-task REPAIR_ONCE", start)
    handoff = workflow[start:end]
    assert 'policy_path = root / "autonomous-loop-policy-admission.json"' in handoff
    assert '"POLICY_DIAGNOSTIC_READY"' in handoff
    assert '"task_execution_proven": False' in handoff
    assert '"no_task_executed": True' in handoff
    assert '"source_evidence_sha256"' in handoff
    assert 'policy.get("held_tasks_resumed") is not False' in handoff
    assert 'policy.get("execution_queue_cleared") is not False' in handoff
    assert 'policy.get("durable_state_modified") is not False' in handoff
    assert 'policy.get("persistent_catalog_modified") is not False' in handoff
    assert '"repair_authorized": False' in handoff
    assert '"patch_authorized": False' in handoff
    assert '"hold_clear_authorized": False' in handoff
    assert '"resume_authorized": False' in handoff
    assert '"merge_deploy_authorized": False' in handoff
    assert handoff.index("POLICY_DIAGNOSTIC_READY") < handoff.index('single_path = root / "minimal-autonomous-loop.jsonl"')
def test_policy_diagnostic_handoff_writes_real_newlines():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("- name: Validate single-worker or multi-lease Recovery AI diagnosis handoff (read-only)")
    end = workflow.index("- name: Admit exact single-task REPAIR_ONCE", start)
    handoff = workflow[start:end]
    assert 'json.dumps(result, indent=2, sort_keys=True) + "\\\\n"' not in handoff
    assert 'out.write("status=POLICY_DIAGNOSTIC_READY\\\\n")' not in handoff
    assert 'out.write("reason=task_admission_" + reason + "\\\\n")' not in handoff


def test_refill_report_schema_accepts_ready_without_exhaustion_reason_and_requires_reason_when_exhausted():
    workflow = RECOVERY.read_text(encoding="utf-8")
    start = workflow.index("elif (", workflow.index("is_exception_diagnostic"))
    end = workflow.index('raise SystemExit("ordinary task refill report failed strict schema validation")', start)
    validation = workflow[start:end]
    assert 'candidate.get("queue_state") == "READY"' in validation
    assert 'candidate.get("exhaustion_reason") is not None' in validation
    assert 'candidate.get("queue_state") == "EXHAUSTED"' in validation
    assert 'not isinstance(candidate.get("exhaustion_reason"), str)' in validation
    assert 'not candidate.get("exhaustion_reason")' in validation
