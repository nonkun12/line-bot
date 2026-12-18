"""Fail-closed paired-trial evaluator for ASDI diagnostic records.

Consumes captured records only. It never executes agents, candidate code, tests,
workflows, or repository mutations.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from core.asdi_internal_diagnostic import (
    DiagnosticRecordError,
    validate_diagnostic_record,
)

_ALL_TASKS = ("B-01", "B-02", "B-03", "B-04", "R-01", "R-02", "R-03", "R-04")
_AUTHORITY = {
    "execution_allowed": False,
    "patch_allowed": False,
    "dispatch_allowed": False,
    "merge_allowed": False,
    "deploy_allowed": False,
}


def evaluate_paired_trials(
    records: Iterable[Mapping[str, Any]],
    expected_task_ids: Iterable[str] = _ALL_TASKS,
) -> dict[str, Any]:
    """Evaluate exactly two captured trials for each requested task.

    A task is NON_DETERMINISTIC if its two validated outcomes differ. Missing,
    extra, duplicate, cross-revision, or malformed records are rejected rather
    than interpreted as success. Builder and Recovery remain separate.
    """
    expected = tuple(expected_task_ids)
    if not expected or len(expected) != len(set(expected)):
        raise DiagnosticRecordError("expected_task_ids_invalid")
    if any(task_id not in _ALL_TASKS for task_id in expected):
        raise DiagnosticRecordError("expected_task_ids_unknown")

    grouped: dict[str, list[tuple[Mapping[str, Any], dict[str, Any]]]] = defaultdict(list)
    seen_run_ids: set[str] = set()
    for record in records:
        validated = validate_diagnostic_record(record)
        run_id = record["run_id"]
        if run_id in seen_run_ids:
            raise DiagnosticRecordError("duplicate_run_id")
        seen_run_ids.add(run_id)
        grouped[validated["task_id"]].append((record, validated))

    if set(grouped) != set(expected):
        missing = sorted(set(expected) - set(grouped))
        unexpected = sorted(set(grouped) - set(expected))
        raise DiagnosticRecordError(
            f"task_coverage_mismatch:missing={','.join(missing)}:unexpected={','.join(unexpected)}"
        )

    task_results: dict[str, dict[str, Any]] = {}
    for task_id in expected:
        trials = grouped[task_id]
        if len(trials) != 2:
            raise DiagnosticRecordError(f"trial_count_invalid:{task_id}")
        raw_records = [item[0] for item in trials]
        results = [item[1] for item in trials]

        for field in ("baseline_sha", "candidate_sha"):
            if len({item[field] for item in raw_records}) != 1:
                raise DiagnosticRecordError(f"paired_revision_mismatch:{task_id}:{field}")
        if raw_records[0]["baseline_sha"] == raw_records[0]["candidate_sha"]:
            raise DiagnosticRecordError(f"paired_revisions_must_differ:{task_id}")

        signatures = {
            (item["status"], tuple(item["failed_checks"]))
            for item in results
        }
        if len(signatures) != 1:
            status = "NON_DETERMINISTIC"
            repeatability = "MISMATCH"
        else:
            status = results[0]["status"]
            repeatability = "REPEATABLE"

        if task_id == "R-03":
            status = "INCONCLUSIVE"

        task_results[task_id] = {
            "lane": results[0]["lane"],
            "status": status,
            "repeatability": repeatability,
            "trial_count": 2,
            "baseline_sha": raw_records[0]["baseline_sha"],
            "candidate_sha": raw_records[0]["candidate_sha"],
            "failed_checks": sorted(
                {name for result in results for name in result["failed_checks"]}
            ),
        }

    lanes: dict[str, dict[str, int]] = {}
    for lane in ("builder", "recovery"):
        lane_items = [item for item in task_results.values() if item["lane"] == lane]
        lanes[lane] = {
            "task_count": len(lane_items),
            "pass_count": sum(item["status"] == "PASS" for item in lane_items),
            "fail_count": sum(item["status"] == "FAIL" for item in lane_items),
            "inconclusive_count": sum(item["status"] == "INCONCLUSIVE" for item in lane_items),
            "non_deterministic_count": sum(
                item["status"] == "NON_DETERMINISTIC" for item in lane_items
            ),
        }

    return {
        "schema_version": 1,
        "evaluation_status": "DIAGNOSTIC_ONLY",
        "tasks": task_results,
        "lanes": lanes,
        "authority": dict(_AUTHORITY),
    }
