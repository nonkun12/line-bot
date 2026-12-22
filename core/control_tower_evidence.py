"""Fail-closed correlation of scheduler, child Loop, and Recovery AI evidence."""
from __future__ import annotations

import json
import re
from typing import Any

_SCHEDULER_PATH = ".github/workflows/distributed-loop-v3-30m-scheduler.yml"
_LOOP_PATH = ".github/workflows/distributed-autonomous-loop.yml"
_RECOVERY_PATH = ".github/workflows/distributed-loop-auto-recovery.yml"
_SHA = re.compile(r"[0-9a-f]{40}")
_TASK_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")


def _jsonl_rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("task_result_artifact_missing")
    rows = []
    for line in value.splitlines():
        if line.strip():
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError("task_result_record_invalid")
            rows.append(item)
    if len(rows) != 1:
        raise ValueError("single_task_result_required")
    return rows


def correlate_loop_evidence(
    scheduler_run: dict[str, Any],
    scheduler_artifacts: dict[str, str],
    child_run: dict[str, Any] | None,
    child_artifacts: dict[str, str] | None,
    recovery_runs: list[dict[str, Any]] | None = None,
    *,
    repository: str,
) -> dict[str, Any]:
    """Correlate immutable run IDs and SHAs; missing or mismatched evidence is UNKNOWN."""
    result: dict[str, Any] = {
        "status": "UNKNOWN",
        "scheduler_run_id": scheduler_run.get("id"),
        "child_run_id": None,
        "task_id": None,
        "task_status": "UNKNOWN",
        "recovery_status": "UNKNOWN",
        "rea_status": "UNKNOWN",
        "reason": "evidence_unverified",
    }
    try:
        scheduler_id = scheduler_run.get("id")
        if (
            type(scheduler_id) is not int
            or scheduler_run.get("path") != _SCHEDULER_PATH
            or scheduler_run.get("head_branch") != "main"
            or scheduler_run.get("repository", {}).get("full_name") != repository
        ):
            raise ValueError("scheduler_run_identity_mismatch")
        scheduler_name = f"scheduler-decision-{scheduler_id}-"
        decision_files = [
            value for name, value in scheduler_artifacts.items()
            if (name == "scheduler-decision.json" or name.startswith(scheduler_name)) and name.endswith(".json")
        ]
        if len(decision_files) != 1:
            raise ValueError("scheduler_decision_artifact_missing_or_ambiguous")
        decision = json.loads(decision_files[0])
        child_id = decision.get("child_loop_run_id")
        if isinstance(child_id, str) and re.fullmatch(r"[1-9][0-9]{0,19}", child_id):
            child_id = int(child_id)
        source_sha = decision.get("head_sha")
        if (
            decision.get("scheduler_run_id") != str(scheduler_id)
            or decision.get("request_id") != str(scheduler_id)
            or decision.get("decision") != "DISPATCHED"
            or type(child_id) is not int
            or not isinstance(source_sha, str)
            or not _SHA.fullmatch(source_sha)
        ):
            raise ValueError("scheduler_decision_identity_invalid")
        result["child_run_id"] = child_id

        if not isinstance(child_run, dict) or not isinstance(child_artifacts, dict):
            raise ValueError("child_run_or_artifact_missing")
        if (
            child_run.get("id") != child_id
            or child_run.get("path") != _LOOP_PATH
            or child_run.get("head_branch") != "main"
            or child_run.get("event") != "workflow_dispatch"
            or child_run.get("head_sha") != source_sha
            or type(child_run.get("run_attempt")) is not int
            or child_run.get("run_attempt") < 1
            or child_run.get("repository", {}).get("full_name") != repository
            or f"request_id={scheduler_id}" not in str(
                child_run.get("name") or child_run.get("display_title") or ""
            )
        ):
            raise ValueError("child_run_identity_mismatch")

        expected_artifact = f"minimal-autonomous-loop-{child_id}-{child_run['run_attempt']}"
        observed_artifact = child_artifacts.get("__artifact_name__")
        if observed_artifact is None:
            raise ValueError("child_task_artifact_missing")
        if observed_artifact != expected_artifact:
            raise ValueError("child_task_artifact_identity_mismatch")
        task_artifact = child_artifacts.get("minimal-autonomous-loop.jsonl")
        if task_artifact is None:
            raise ValueError("child_task_artifact_missing")
        rows = _jsonl_rows(task_artifact)
        row = rows[0]
        task_id = row.get("task_id")
        if (
            not isinstance(task_id, str)
            or not _TASK_ID.fullmatch(task_id)
            or row.get("base_sha") != source_sha
            or row.get("status") not in {"PASS", "FAIL"}
            or type(row.get("exit_code")) is not int
        ):
            raise ValueError("task_result_identity_or_status_invalid")
        result["task_id"] = task_id
        result["task_status"] = row["status"]

        recovery = row.get("recovery_ai")
        if not isinstance(recovery, dict) or recovery.get("recorded") is not True:
            result["recovery_status"] = "UNKNOWN"
        else:
            decision_record = recovery.get("decision")
            if not isinstance(decision_record, dict) or decision_record.get("task_id") != task_id:
                result["recovery_status"] = "UNKNOWN"
            elif decision_record.get("action") == "HOLD":
                result["recovery_status"] = "HOLD"
            elif decision_record.get("action") == "REPAIR_ONCE":
                matches = [
                    run for run in (recovery_runs or [])
                    if isinstance(run, dict)
                    and run.get("path") == _RECOVERY_PATH
                    and run.get("head_branch") == "main"
                    and run.get("event") == "workflow_dispatch"
                    and f"source_run_id={child_id}" in str(
                        run.get("name") or run.get("display_title") or ""
                    )
                ]
                result["recovery_status"] = (
                    f"DISPATCHED:{matches[-1].get('id')}" if len(matches) == 1
                    else "UNKNOWN"
                )
            else:
                result["recovery_status"] = "UNKNOWN"

        report = child_artifacts.get("distributed-final-report.txt", "")
        if isinstance(report, str):
            for line in report.splitlines():
                if line.strip().startswith("- REA独立検証:"):
                    result["rea_status"] = line.split(":", 1)[1].strip()
                    break
        if result["rea_status"] == "UNKNOWN":
            result["rea_status"] = "NOT_CONFIRMED"

        if row["status"] == "FAIL" or result["recovery_status"] == "HOLD":
            result["status"] = "FAIL"
        elif row["status"] == "PASS" and result["rea_status"].startswith("PASS"):
            result["status"] = "PASS"
        else:
            result["status"] = "UNKNOWN"
        result["reason"] = "correlated"
        return result
    except (ValueError, TypeError, AttributeError, KeyError, json.JSONDecodeError) as exc:
        result["reason"] = str(exc) or "evidence_invalid"
        return result
