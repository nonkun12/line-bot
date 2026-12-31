from pathlib import Path
import re


def test_v3_scheduler_summary_matches_actual_cron_minutes():
    workflow = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    cron = re.search(r'^\s*- cron:\s*["\']([^"\']+)["\']', workflow, re.MULTILINE)
    summary = re.search(r"Scheduler triggers: every 30 minutes \(UTC minutes 17 and 47\)", workflow)
    assert cron is not None
    assert summary is not None
    assert "Enforce 25-minute scheduler dispatch cooldown" in workflow
    assert "25 minutes ago" in workflow
    assert cron.group(1) == "17,47 * * * *"


def test_v3_scheduler_dispatch_uses_only_declared_loop_inputs():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    loop = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    dispatch = scheduler.split("name: Dispatch three-worker distributed development cycle", 1)[1].split("name: Write machine-readable scheduler decision", 1)[0]
    declared = loop.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
    passed = re.findall(r"-f ([a-zA-Z0-9_]+)=", dispatch)
    assert passed
    assert "execution_approval" not in passed
    for name in passed:
        assert re.search(rf"^      {re.escape(name)}:", declared, re.MULTILINE), name
    assert "-f max_tasks=3" in dispatch
    assert "-f enable_three_worker_trial=true" in dispatch
    assert '-f orca_multi_lease_task_ids_json="$TASK_IDS_JSON"' in dispatch
    assert "-f policy_dispatch=30m_scheduler" in dispatch
    assert "steps.worker_batch.outputs.ready == 'true'" in dispatch
    assert "Require one exact current-SHA Ed25519-verified three-worker batch" in scheduler
    assert "No single-worker fallback" in scheduler
    assert "orca_multi_lease_task_ids_json:" in declared


def test_v3_scheduler_never_falls_back_to_one_worker_when_three_worker_batch_is_missing():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    gate = scheduler.split("name: Require one exact current-SHA Ed25519-verified three-worker batch", 1)[1].split(
        "name: Dispatch three-worker distributed development cycle", 1
    )[0]
    assert "scripts.orca_multi_lease_scheduler_selection" in gate
    assert "state/multi-lease-queue.json?ref=orca-state" in gate
    assert "No single-worker fallback is allowed." in gate
    assert "steps.worker_batch.outputs.ready == 'true'" in scheduler
    assert 'echo "- Target task limit: 3' in scheduler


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

    # Both owners serialize dispatch decisions through the same lock.
    assert "group: distributed-loop-dispatch-control" in scheduler
    assert "group: distributed-loop-dispatch-control" in continuation


def test_scheduler_documentation_matches_three_worker_runtime_contract():
    workflow = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    docs = Path("docs/rea/DISTRIBUTED_LOOP_30M_SCHEDULER.md").read_text(encoding="utf-8")

    assert 'cron: "17,47 * * * *"' in workflow
    assert "max_tasks=3" in workflow
    assert "max_tasks=1" not in workflow
    assert "17,47 * * * *" in docs
    assert "max_tasks=3" in docs
    assert "max_tasks=1" not in docs
    assert "current" in docs and "SHA" in docs
    assert "Ed25519" in docs
    assert "no single-worker fallback" in docs
    assert "schedule" in docs and "three-worker evidence" in docs
