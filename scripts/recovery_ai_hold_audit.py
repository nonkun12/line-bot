"""Read-only audit of durable Recovery AI holds against the task catalog.

The report classifies evidence requirements; it never clears holds or approves tasks.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


KNOWN_HOLD_REASONS = {
    "non_repairable_failure": "human_review_required",
    "repair_budget_exhausted": "human_review_required",
}


def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot_read_{path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"invalid_object_{path.name}")
    return value


def audit_holds(catalog: dict, durable_state: dict) -> dict:
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise ValueError("invalid_task_catalog")
    recovery = durable_state.get("recovery_ai")
    if not isinstance(recovery, dict) or (type(recovery.get("schema_version")) is not int or recovery.get("schema_version") != 1):
        raise ValueError("invalid_recovery_ai_state")
    recovery_tasks = recovery.get("tasks")
    if not isinstance(recovery_tasks, dict):
        raise ValueError("invalid_recovery_task_map")

    catalog_by_id = {}
    for task in catalog["tasks"]:
        if not isinstance(task, dict) or not isinstance(task.get("id"), str):
            raise ValueError("invalid_catalog_task")
        task_id = task["id"]
        if task_id in catalog_by_id:
            raise ValueError("duplicate_catalog_task_id")
        catalog_by_id[task_id] = task

    completed = durable_state.get("completed", [])
    if not isinstance(completed, list) or not all(isinstance(item, str) for item in completed):
        raise ValueError("invalid_completed_state")
    completed_ids = set(completed)

    rows = []
    for task_id, state in sorted(recovery_tasks.items()):
        if not isinstance(task_id, str) or not isinstance(state, dict):
            raise ValueError("invalid_recovery_task_entry")
        if state.get("held") is not True:
            continue
        task = catalog_by_id.get(task_id)
        reason = state.get("hold_reason")
        if reason in KNOWN_HOLD_REASONS:
            classification = KNOWN_HOLD_REASONS[reason]
        elif not isinstance(reason, str) or not reason.strip():
            classification = "legacy_hold_evidence_required"
        else:
            classification = "unrecognized_hold_reason_review_required"
        rows.append({
            "task_id": task_id,
            "classification": classification,
            "hold_reason": reason if isinstance(reason, str) else None,
            "last_category": state.get("last_category") if isinstance(state.get("last_category"), str) else None,
            "consecutive_failures": state.get("consecutive_failures"),
            "same_fingerprint_attempts": state.get("same_fingerprint_attempts"),
            "catalog_present": task is not None,
            "execution_approved": task.get("execution_approved") is True if task else False,
            "completed": task_id in completed_ids,
            "allowed_paths": task.get("allowed_paths", []) if task else [],
            "queue_eligible": False,
        })

    counts = Counter(row["classification"] for row in rows)
    return {
        "schema_version": 1,
        "mode": "read_only",
        "holds_cleared": 0,
        "tasks_approved": 0,
        "held_task_count": len(rows),
        "classification_counts": dict(sorted(counts.items())),
        "tasks": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = audit_holds(_read_object(args.catalog), _read_object(args.state))
    rendered = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
