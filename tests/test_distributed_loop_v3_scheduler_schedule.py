from pathlib import Path
import re


def test_v3_scheduler_summary_matches_actual_cron_minutes():
    workflow = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    cron = re.search(r'^\s*- cron:\s*["\']([^"\']+)["\']', workflow, re.MULTILINE)
    summary = re.search(r"Scheduler triggers: every 30 minutes \(UTC minutes ([0-9]+ and [0-9]+)\)", workflow)
    assert cron is not None
    assert summary is not None
    minutes = ",".join(summary.group(1).split(" and "))
    assert cron.group(1) == f"{minutes} * * * *"



def test_v3_scheduler_dispatch_uses_only_declared_loop_inputs():
    scheduler = Path(".github/workflows/distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    loop = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    dispatch = scheduler.split("name: Dispatch one-task distributed development cycle", 1)[1].split("name: Write machine-readable scheduler decision", 1)[0]
    declared = loop.split("  workflow_dispatch:", 1)[1].split("\npermissions:", 1)[0]
    passed = re.findall(r"-f ([a-zA-Z0-9_]+)=", dispatch)
    assert passed
    assert "execution_approval" not in passed
    for name in passed:
        assert re.search(rf"^      {re.escape(name)}:", declared, re.MULTILINE), name
    assert "-f max_tasks=1" in dispatch
    assert "-f policy_dispatch=30m_scheduler" in dispatch
