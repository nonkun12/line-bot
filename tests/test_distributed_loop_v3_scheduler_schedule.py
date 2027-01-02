from pathlib import Path
import re


def test_v3_scheduler_is_explicitly_paused_and_documents_future_cadence():
    workflow = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    event_block = workflow.split("on:", 1)[1].split("permissions:", 1)[0]
    summary = re.search(r"Scheduler status: PAUSED; planned cadence after re-enable is UTC minutes 17 and 47", workflow)
    assert "schedule:" not in event_block
    assert "workflow_dispatch:" in event_block
    job = workflow.split("  dispatch-one-bounded-cycle:", 1)[1].split("    steps:", 1)[0]
    assert "if: github.event_name == 'schedule'" in job
    assert summary is not None
    assert "Enforce 25-minute scheduler dispatch cooldown" in workflow
    assert "25 minutes ago" in workflow


def test_v3_scheduler_dispatch_uses_only_declared_loop_inputs():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    loop = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    dispatch = scheduler.split("name: Dispatch single-worker distributed development cycle", 1)[1].split("name: Write machine-readable scheduler decision", 1)[0]
    declared = loop.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
    passed = re.findall(r"-f ([a-zA-Z0-9_]+)=", dispatch)
    assert passed
    assert "execution_approval" not in passed
    for name in passed:
        assert re.search(rf"^      {re.escape(name)}:", declared, re.MULTILINE), name
    assert "-f max_tasks=1" in dispatch
    assert "-f enable_three_worker_trial=false" in dispatch
    assert "orca_multi_lease_task_ids_json" not in passed
    assert "-f policy_dispatch=30m_scheduler" in dispatch
    assert "steps.worker_mode.outputs.ready == 'true'" in dispatch
    assert "enable_three_worker_trial=true" not in dispatch


def test_v3_scheduler_bootstraps_single_worker_before_three_worker_trial():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    dispatch = scheduler.split("name: Dispatch single-worker distributed development cycle", 1)[1].split(
        "name: Write machine-readable scheduler decision", 1
    )[0]
    assert "max_tasks=1" in dispatch
    assert "enable_three_worker_trial=false" in dispatch
    assert "orca_multi_lease_task_ids_json" not in dispatch
    assert "Require one exact current-SHA Ed25519-verified three-worker batch" not in scheduler
    assert "Single-worker bootstrap only" in scheduler
    assert "task completion, patch generation, and independent REA PASS in the same run" in scheduler
    assert "Target task limit: 1" in scheduler



def test_v3_remains_the_root_scheduler_when_bounded_chaining_is_opted_in():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    continuation = Path(".github/workflows/continuous-distributed-loop.yml").read_text(encoding="utf-8")

    # Chaining must never disable the only periodic root entry point.
    assert "if: vars.CHAINED_LOOP_ENABLED != 'true'" not in scheduler
    assert "SKIPPED_CHAINED_LOOP_OWNER" not in scheduler
    assert "CHAINED_LOOP_ENABLED" not in scheduler

    # The chain remains a post-success continuation, not a second scheduler.
    assert "workflow_run:" in continuation
    assert "github.event.workflow_run.conclusion == 'success'" in continuation
    assert "github.event.workflow_run.event == 'workflow_dispatch'" in continuation
    assert 'if [[ "$CHAINED_LOOP_ENABLED" != "true" ]]' in continuation
    assert "cron:" not in continuation

    # Every automatic Loop starter must serialize through the exact same lock.
    post_repair = Path(".github/workflows/post-repair-loop-rerun.yml").read_text(encoding="utf-8")
    scheduler_group = re.search(r"^  group: (.+)$", scheduler, re.MULTILINE)
    continuation_group = re.search(r"^  group: (.+)$", continuation, re.MULTILINE)
    post_repair_group = re.search(r"^  group: (.+)$", post_repair, re.MULTILINE)
    assert scheduler_group and continuation_group and post_repair_group
    assert scheduler_group.group(1) == continuation_group.group(1) == post_repair_group.group(1) == "distributed-loop-dispatch-control"


def test_scheduler_documentation_matches_single_worker_bootstrap_contract():
    workflow = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    docs = Path("docs/rea/DISTRIBUTED_LOOP_30M_SCHEDULER.md").read_text(encoding="utf-8")

    event_block = workflow.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "schedule:" not in event_block
    assert "PAUSED" in workflow
    assert "max_tasks=1" in workflow
    assert "enable_three_worker_trial=false" in workflow
    assert "17,47 * * * *" in docs
    assert "max_tasks=1" in docs
    assert "single-worker LOOP success" in docs
    assert "independent REA returned PASS" in docs
    assert "three-worker" in docs
