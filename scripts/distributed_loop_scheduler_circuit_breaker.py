"""Fail-closed circuit breaker for consecutive scheduler workflow failures."""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_FAILURE_THRESHOLD = 2


def consecutive_scheduler_failures(
    runs: Any, *, current_run_id: str, threshold: int = DEFAULT_FAILURE_THRESHOLD
) -> int:
    """Count newest consecutive completed failures, excluding this scheduler run."""
    if not isinstance(runs, list) or not current_run_id or threshold < 1:
        raise ValueError("invalid scheduler run evidence")
    normalized: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("invalid scheduler run record")
        run_id = run.get("id")
        status = run.get("status")
        conclusion = run.get("conclusion")
        created_at = run.get("created_at")
        if not isinstance(run_id, (str, int)) or not str(run_id):
            raise ValueError("scheduler run id missing")
        if status not in {"queued", "in_progress", "completed", "waiting", "requested", "pending"}:
            raise ValueError("scheduler run status missing or unknown")
        if not isinstance(created_at, str):
            raise ValueError("scheduler run timestamp missing")
        try:
            timestamp = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid scheduler run timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("scheduler run timestamp must include timezone")
        if status == "completed":
            if conclusion not in {"success", "failure", "cancelled", "timed_out", "action_required", "neutral", "skipped"}:
                raise ValueError("completed scheduler run has unknown conclusion")
        elif conclusion is not None:
            raise ValueError("incomplete scheduler run has a conclusion")
        if str(run_id) == current_run_id or status != "completed":
            continue
        normalized.append({"conclusion": conclusion, "created_at": timestamp})

    normalized.sort(key=lambda item: item["created_at"], reverse=True)
    failures = 0
    for run in normalized:
        if run["conclusion"] == "failure":
            failures += 1
            if failures >= threshold:
                break
        else:
            break
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-file", required=True)
    parser.add_argument("--current-run-id", required=True)
    parser.add_argument("--threshold", type=int, default=DEFAULT_FAILURE_THRESHOLD)
    args = parser.parse_args()
    try:
        payload = json.loads(Path(args.runs_file).read_text(encoding="utf-8"))
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        failures = consecutive_scheduler_failures(
            runs, current_run_id=args.current_run_id, threshold=args.threshold
        )
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"SCHEDULER_CIRCUIT_BREAKER=UNKNOWN ({type(exc).__name__})")
        return 2
    if failures >= args.threshold:
        print(f"SCHEDULER_CIRCUIT_BREAKER=OPEN consecutive_failures={failures}")
        return 1
    print(f"SCHEDULER_CIRCUIT_BREAKER=CLEAR consecutive_failures={failures}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
