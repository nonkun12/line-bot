"""Contract tests for the 30-minute Distributed Loop schedule."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_loop_v2_scheduler_is_frozen_and_retained_for_audit():
    scheduler = ROOT / ".github" / "workflows" / "distributed-loop-30m-scheduler-v2.yml"
    text = scheduler.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_call:" in event_block
    assert "schedule:" not in event_block
    assert "workflow_dispatch:" not in event_block
    assert "FROZEN" in text
    assert "if: github.run_id == '0'" in text
    # Preserve the former implementation for audit, but never execute it.
    assert "gh workflow run distributed-autonomous-loop.yml" in text
    assert "Write machine-readable scheduler decision" in text
    assert "scheduler-decision-${{ github.run_id }}" in text


def test_distributed_loop_is_not_a_second_scheduled_entrypoint():
    text = WORKFLOW.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "schedule:" not in event_block
    assert "workflow_dispatch:" in event_block


def test_scheduled_loop_is_bounded_to_one_task_and_serialized():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "github.event_name == 'schedule' && '1'" in text
    assert "group: distributed-autonomous-loop-execution-recovery-20261221" in text
    assert "cancel-in-progress: false" in text
    assert "AUTO_APPLY_PATCH: 'false'" in text
    assert "AUTO_DEPLOY: 'false'" in text


def test_recovery_ai_durable_write_refreshes_freshness_timestamp():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "recovery['state_updated_at'] = datetime.now(timezone.utc).isoformat()" in text
    assert "data['recovery_ai'] = recovery" in text



def test_recovery_ai_readback_ignores_only_freshness_timestamp_and_validates_it():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "durable_compare.pop('state_updated_at', None)" in text
    assert "expected_compare.pop('state_updated_at', None)" in text
    assert "datetime.fromisoformat(timestamp.replace('Z', '+00:00'))" in text
    assert "if durable_compare != expected_compare:" in text
    assert "Recovery AI durable read-back mismatch" in text


def test_scheduler_skips_tasks_waiting_for_auto_repair_review():
    scheduler = (ROOT / ".github" / "workflows" / "distributed-loop-30m-scheduler-v2.yml").read_text(encoding="utf-8")
    assert "Respect durable Recovery AI repair-review barrier" in scheduler
    assert "SKIPPED_RECOVERY_REVIEW_REQUIRED" in scheduler
    assert "SKIPPED_RECOVERY_STATE_UNREADABLE" in scheduler
    assert "steps.recovery_review.outputs.dispatch == 'true'" in scheduler
    assert "RECOVERY_REVIEW_DECISION" in scheduler


def test_loop_v3_scheduler_is_paused_until_strict_single_worker_proof():
    scheduler = ROOT / ".github" / "workflows" / "distributed-loop-v3-30m-scheduler.yml"
    text = scheduler.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "schedule:" not in event_block
    assert "workflow_dispatch:" in event_block
    assert "strict single-worker" in text
    assert "25-minute dispatch cooldown" in text
    assert "Enforce 25-minute scheduler dispatch cooldown" in text
    assert "SKIPPED_RECENT_SCHEDULER_RUN" in text
    assert "actions/workflows/distributed-autonomous-loop.yml/runs?per_page=100" in text
    assert '.event == "workflow_dispatch"' in text
    assert "policy_dispatch=30m_scheduler" in text
    assert 'test("request_id=[0-9]+")' in text
    monitor = (ROOT / "scripts" / "distributed_loop_monitor.py").read_text(encoding="utf-8")
    assert "scheduled_minutes = (17, 47)" in monitor
    assert '"17,47 * * * * (UTC)"' in monitor
    assert 'schedule_enabled = "schedule:" in event_block' in monitor
    assert "PAUSED_PENDING_STRICT_SINGLE_WORKER_PROOF" in monitor
    assert "steps.cooldown.outputs.dispatch == 'true'" in text
    assert "workflow_dispatch:" in event_block
    assert "if: github.run_id == '0'" not in text
    assert "gh workflow run distributed-autonomous-loop.yml" in text
    assert "-f max_tasks=1" in text
    assert "-f enable_three_worker_trial=false" in text
    assert "orca_multi_lease_task_ids_json" not in text
    assert "steps.worker_mode.outputs.ready == 'true'" in text
    assert "enable_three_worker_trial=true" not in text
    assert "-f policy_dispatch=30m_scheduler" in text
    assert "-f execution_approval=DENY" not in text
    assert "Execution approval: DENY" in text
    assert "GLOBAL_HOLD_CONTROL_ISSUE" in text
    # V3 must not pin a task ID or bypass the shared fail-closed refill logic.
    assert "SELECTED_TASK_ID" not in text
    assert "selected_task_id" not in text
    assert "recovery_review" not in text
    refill = WORKFLOW.read_text(encoding="utf-8")
    assert "python -m scripts.autonomous_task_refill" in refill
    assert "--catalog .github/autonomous-loop-task-catalog.json" in refill
    assert "--completed-state /tmp/autonomous-loop-state.json" in refill
    assert "--output /tmp/autonomous-loop-runtime-queue.json" in refill
    assert "scheduler-decision-${{ github.run_id }}" in text


def test_orca_and_rea_handoffs_are_aligned_between_main_loop_and_v3():
    main = WORKFLOW.read_text(encoding="utf-8")
    scheduler = (ROOT / ".github" / "workflows" / "distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    observer = "python scripts/orca_github_phase1_observer.py"
    assert observer in main
    assert observer in scheduler
    assert "scripts/rea_verification_wait.py" in main
    assert "python -m scripts.rea_finalization_guard" in main
    assert '"rea_handoff_status": "PENDING_CHILD_LOOP"' in scheduler
    assert '"rea_evidence_status": "PENDING_CHILD_LOOP"' in scheduler
    for flag in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"):
        assert f'"{flag}": False' in scheduler
    assert '"execution_enabled": False' in scheduler
    assert "not a dispatch gate" in scheduler

def test_read_only_monitor_collects_v3_scheduler_runs():
    monitor = ROOT / ".github" / "workflows" / "distributed-loop-monitor.yml"
    text = monitor.read_text(encoding="utf-8")
    assert "distributed-loop-v3-30m-scheduler.yml" in text
    script = (ROOT / "scripts" / "distributed_loop_monitor.py").read_text(encoding="utf-8")
    assert '".github/workflows/distributed-loop-v3-30m-scheduler.yml"' in script


def test_recovery_policy_skipped_without_candidate_is_a_safe_skip():
    recovery = (ROOT / ".github" / "workflows" / "distributed-loop-auto-recovery.yml").read_text(encoding="utf-8")
    assert 'policy_status == "POLICY_SKIPPED" and candidate_id is None' in recovery
    assert '"status": "SKIPPED"' in recovery
    assert '"reason_code": "no_candidate_passed_current_source_and_state_validation"' in recovery
    assert 'policy_status == "POLICY_BLOCKED"' in recovery
    assert 'policy.get("held_tasks_resumed") is not False' in recovery
    assert '"repair_authorized": False' in recovery
    assert '"execution_authorized": False' in recovery
    assert '"merge_deploy_authorized": False' in recovery


def test_post_merge_loop_rerun_requires_explicit_automation_label():
    rerun = (ROOT / ".github" / "workflows" / "post-repair-loop-rerun.yml").read_text(encoding="utf-8")
    job = rerun.split("  dispatch-single-worker-loop:", 1)[1].split("    runs-on:", 1)[0]
    assert "contains(github.event.pull_request.labels.*.name, 'automation')" in job
    assert "github.event.action == 'closed' ||" not in job
