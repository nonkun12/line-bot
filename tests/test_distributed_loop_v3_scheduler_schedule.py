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
