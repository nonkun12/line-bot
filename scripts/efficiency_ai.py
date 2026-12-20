"""Read-only Efficiency AI: identify measurable CI/Loop bottlenecks.

The analyzer proposes optimizations from GitHub Actions history. It never
changes workflows, skips required checks, dispatches jobs, or grants approval.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_RUNS = 500
MIN_SAMPLE = 3


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _runs(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        values = payload.get("workflow_runs")
    elif isinstance(payload, list):
        values = []
        for page in payload:
            if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
                return []
            values.extend(page["workflow_runs"])
    else:
        return []
    if not isinstance(values, list):
        return []
    return [item for item in values[:MAX_RUNS] if isinstance(item, dict)]


def analyze_efficiency(payload: Any) -> dict[str, Any]:
    """Return evidence-backed bottlenecks and bounded optimization proposals."""
    runs = _runs(payload)
    workflows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    failures: Counter[str] = Counter()
    blocked: Counter[str] = Counter()
    outcome_counts: Counter[str] = Counter()
    queued_seconds: list[float] = []
    total_seconds: list[float] = []
    completed = 0

    for run in runs:
        name = str(run.get("name") or run.get("path") or "unknown")[:160]
        created = _time(run.get("created_at"))
        started = _time(run.get("run_started_at"))
        finished = _time(run.get("updated_at")) if run.get("status") == "completed" else None
        if created and started and started >= created:
            queued_seconds.append((started - created).total_seconds())
        if started and finished and finished >= started:
            total_seconds.append((finished - started).total_seconds())
            completed += 1
        workflows[name].append(run)
        status = str(run.get("status") or "unknown")
        conclusion = str(run.get("conclusion") or ("BLOCKED_WAITING" if status == "waiting" else ("in_progress" if status != "completed" else "unknown")))
        outcome_counts[conclusion] += 1
        fingerprint = name + ":" + str(run.get("head_sha") or "unknown")[:12]
        if conclusion in {"failure", "timed_out", "startup_failure"}:
            failures[fingerprint] += 1
        elif conclusion in {"action_required", "stale", "BLOCKED_WAITING"}:
            blocked[fingerprint] += 1

    workflow_stats = []
    for name, items in workflows.items():
        durations = []
        waits = []
        for run in items:
            created, started = _time(run.get("created_at")), _time(run.get("run_started_at"))
            finished = _time(run.get("updated_at")) if run.get("status") == "completed" else None
            if created and started and started >= created:
                waits.append((started - created).total_seconds())
            if started and finished and finished >= started:
                durations.append((finished - started).total_seconds())
        workflow_stats.append({
            "workflow": name,
            "runs": len(items),
            "completed_samples": len(durations),
            "median_duration_seconds": round(statistics.median(durations), 1) if durations else None,
            "median_queue_seconds": round(statistics.median(waits), 1) if waits else None,
            "failure_count": sum(item.get("conclusion") == "failure" for item in items),
        })
    workflow_stats.sort(
        key=lambda item: (item["median_duration_seconds"] or 0, item["runs"]),
        reverse=True,
    )

    recommendations = []
    if len(queued_seconds) >= MIN_SAMPLE:
        median_wait = statistics.median(queued_seconds)
        if median_wait >= 120:
            recommendations.append({
                "priority": "high" if median_wait >= 300 else "medium",
                "code": "QUEUE_WAIT",
                "evidence": {"samples": len(queued_seconds), "median_seconds": round(median_wait, 1)},
                "proposal": "Reduce runner queue contention: inspect overlapping workflow concurrency groups and schedule noncritical read-only jobs away from peak CI windows.",
                "guardrail": "Do not cancel required checks or weaken approval gates.",
            })
    if len(total_seconds) >= MIN_SAMPLE:
        median_duration = statistics.median(total_seconds)
        if median_duration >= 300:
            recommendations.append({
                "priority": "medium",
                "code": "LONG_WORKFLOW_RUNTIME",
                "evidence": {"samples": len(total_seconds), "median_seconds": round(median_duration, 1)},
                "proposal": "Profile the slowest workflow jobs; cache immutable dependencies and split independent test groups only where test isolation is proven.",
                "guardrail": "Keep the same test coverage and required-check semantics.",
            })
    repeated = [
        {"workflow_and_commit": key, "failures": count}
        for key, count in failures.items() if count >= 2
    ]
    repeated_blocks = [
        {"workflow_and_commit": key, "blocks": count}
        for key, count in blocked.items() if count >= 2
    ]
    if repeated_blocks:
        recommendations.append({
            "priority": "high",
            "code": "REPEATED_BLOCK",
            "evidence": {"fingerprints": sorted(repeated_blocks, key=lambda x: (-x["blocks"], x["workflow_and_commit"]))[:10]},
            "proposal": "Trace the repeated approval, environment, or policy gate using the exact run evidence; fix configuration or evidence collection without weakening the gate.",
            "guardrail": "Never reinterpret action_required or stale as approval; do not bypass protected environments.",
        })
    if repeated:
        recommendations.append({
            "priority": "high",
            "code": "REPEATED_FAILURE",
            "evidence": {"fingerprints": sorted(repeated, key=lambda x: (-x["failures"], x["workflow_and_commit"]))[:10]},
            "proposal": "Fix the recurring failure cause once and add a focused regression test before retrying the affected workflow.",
            "guardrail": "Never auto-retry nontransient failures or bypass Recovery AI HOLD.",
        })
    if not recommendations:
        recommendations.append({
            "priority": "info",
            "code": "NO_CONFIRMED_BOTTLENECK",
            "evidence": {"runs": len(runs), "completed_samples": completed},
            "proposal": "Collect more run history; do not remove checks based on insufficient evidence.",
            "guardrail": "Read-only analysis; no workflow or state changes.",
        })

    return {
        "schema_version": 1,
        "status": "ANALYZED" if runs else "INSUFFICIENT_DATA",
        "mode": "READ_ONLY",
        "sampled_runs": len(runs),
        "outcome_counts": dict(sorted(outcome_counts.items())),
        "failure_fingerprints": len(failures),
        "blocked_fingerprints": len(blocked),
        "completed_duration_samples": completed,
        "median_duration_seconds": round(statistics.median(total_seconds), 1) if total_seconds else None,
        "median_queue_seconds": round(statistics.median(queued_seconds), 1) if queued_seconds else None,
        "slowest_workflows": workflow_stats[:10],
        "recommendations": recommendations,
        "patch_authorized": False,
        "dispatch_allowed": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-json", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        payload = json.loads(Path(args.runs_json).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        payload = None
    report = analyze_efficiency(payload)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "recommendations": len(report["recommendations"])}))
    return 0 if report["status"] == "ANALYZED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
