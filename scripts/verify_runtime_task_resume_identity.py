"""Verify an exact run-local policy task before staging Recovery AI resume review.

This validates historical task identity only. It does not clear HOLD, authorize
execution, or mutate durable state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

REPOSITORY = "nonkun12/line-bot"
WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
TASK_ID_RE = re.compile(r"^review-coverage-gap-[a-f0-9]{10}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("runtime admission evidence is unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError("runtime admission evidence must be an object")
    return value


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SHA_RE.fullmatch(value):
        raise ValueError(f"{label} is invalid")
    return value


def verify_runtime_task_identity(
    *,
    task_id: str,
    failure_run_id: int,
    runtime_queue: dict[str, Any],
    runtime_catalog: dict[str, Any],
    runtime_catalog_bytes: bytes,
    admission: dict[str, Any],
    result_rows: list[dict[str, Any]],
    failure_run: dict[str, Any],
    failure_log: str,
    durable_state: dict[str, Any],
) -> dict[str, Any]:
    """Bind one run-local policy task to its failed run and durable HOLD record."""
    if not TASK_ID_RE.fullmatch(task_id):
        raise ValueError("runtime task ID is outside the admitted task class")
    if type(failure_run_id) is not int or failure_run_id < 1:
        raise ValueError("failure run ID is invalid")
    attempt = failure_run.get("run_attempt")
    if (failure_run.get("id") != failure_run_id
            or type(attempt) is not int or attempt < 1
            or failure_run.get("path") != WORKFLOW
            or failure_run.get("conclusion") != "failure"
            or not isinstance(failure_run.get("repository"), dict)
            or failure_run["repository"].get("full_name") != REPOSITORY):
        raise ValueError("failed workflow run identity or attempt mismatch")
    base_sha = _sha(failure_run.get("head_sha"), "failed run SHA")

    if (runtime_queue.get("version") != 1
            or runtime_queue.get("max_tasks_per_run") != 1
            or not isinstance(runtime_queue.get("tasks"), list)
            or len(runtime_queue["tasks"]) != 1):
        raise ValueError("runtime queue must contain exactly one admitted task")
    queue_task = runtime_queue["tasks"][0]
    if not isinstance(queue_task, dict) or queue_task.get("id") != task_id:
        raise ValueError("runtime queue task identity mismatch")

    catalog_tasks = runtime_catalog.get("tasks")
    if not isinstance(catalog_tasks, list):
        raise ValueError("runtime policy catalog is invalid")
    catalog_matches = [item for item in catalog_tasks
                       if isinstance(item, dict) and item.get("id") == task_id]
    if len(catalog_matches) != 1:
        raise ValueError("runtime policy catalog task must match exactly once")
    catalog_task = catalog_matches[0]
    if (catalog_task.get("execution_approved") is not True
            or catalog_task.get("instruction") != queue_task.get("instruction")
            or catalog_task.get("allowed_paths") != queue_task.get("allowed_paths")):
        raise ValueError("runtime queue differs from its admitted catalog identity")

    catalog_digest = hashlib.sha256(runtime_catalog_bytes).hexdigest()
    if (admission.get("version") != 1
            or admission.get("status") != "POLICY_ADMITTED"
            or admission.get("policy_version") != "test-only-append-v1"
            or admission.get("execution_scope") != "one_test_file_append_only"
            or admission.get("admitted_task_id") != task_id
            or admission.get("base_sha") != base_sha
            or admission.get("admitted_catalog_sha256") != catalog_digest
            or admission.get("admitted_allowed_path") != "tests/test_line_development_worker_v2.py"
            or admission.get("persistent_catalog_modified") is not False
            or admission.get("durable_state_modified") is not False
            or admission.get("held_tasks_resumed") is not False):
        raise ValueError("policy admission receipt does not bind this run and catalog")
    paths = queue_task.get("allowed_paths")
    if paths != ["tests/test_line_development_worker_v2.py"]:
        raise ValueError("runtime task path scope is not the exact admitted test file")
    instruction = queue_task.get("instruction")
    if not isinstance(instruction, str) or not instruction.startswith(
        "自律ポリシー test-only-append-v1 による限定テストタスクです。"
    ):
        raise ValueError("runtime task instruction is not the admitted policy contract")

    if len(result_rows) != 1:
        raise ValueError("failed run must contain exactly one task result")
    result = result_rows[0]
    instruction_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    paths_digest = hashlib.sha256(
        json.dumps(paths, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    approval = result.get("execution_approval")
    recovery = result.get("recovery_ai")
    decision = recovery.get("decision") if isinstance(recovery, dict) else None
    fingerprint = decision.get("fingerprint") if isinstance(decision, dict) else None
    if (result.get("task_id") != task_id
            or result.get("status") != "FAIL"
            or result.get("failure_code") != "invalid_task"
            or result.get("base_sha") != base_sha
            or result.get("instruction_sha256") != instruction_digest
            or result.get("allowed_paths_sha256") != paths_digest
            or not isinstance(approval, dict)
            or approval.get("gate") != "PASS"
            or approval.get("scope") != "run_local_test_policy"
            or approval.get("actor") != "policy-admission"
            or approval.get("task_id") != task_id
            or approval.get("instruction_sha256") != instruction_digest
            or approval.get("allowed_paths_sha256") != paths_digest
            or approval.get("base_sha") != base_sha
            or approval.get("execution_authorized") is not True
            or not isinstance(decision, dict)
            or decision.get("action") != "HOLD"
            or decision.get("reason") != "non_repairable_failure"
            or decision.get("task_id") != task_id
            or not isinstance(fingerprint, str)
            or not DIGEST_RE.fullmatch(fingerprint)):
        raise ValueError("failed task result does not bind the admitted task identity")

    if f"MINIMAL_LOOP:HALT task={task_id}" not in failure_log:
        raise ValueError("failed run log does not identify the exact halted task")
    recovery_state = durable_state.get("recovery_ai")
    records = recovery_state.get("tasks") if isinstance(recovery_state, dict) else None
    record = records.get(task_id) if isinstance(records, dict) else None
    if (not isinstance(record, dict)
            or record.get("held") is not True
            or record.get("last_category") != "invalid_task"
            or record.get("last_fingerprint") != fingerprint):
        raise ValueError("durable Recovery AI HOLD does not match failed-run fingerprint")

    return {
        "status": "RUNTIME_TASK_IDENTITY_VERIFIED_NO_RESUME_AUTHORITY",
        "task_id": task_id,
        "failure_run_id": failure_run_id,
        "base_sha": base_sha,
        "policy_version": "test-only-append-v1",
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": paths_digest,
        "failure_fingerprint": fingerprint,
        "hold_preserved": True,
        "execution_authorized": False,
        "hold_clear_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--runtime-queue", required=True)
    parser.add_argument("--runtime-catalog", required=True)
    parser.add_argument("--admission", required=True)
    parser.add_argument("--results-jsonl", required=True)
    parser.add_argument("--failure-run", required=True)
    parser.add_argument("--failure-log", required=True)
    parser.add_argument("--durable-state", required=True)
    args = parser.parse_args()
    try:
        catalog_path = Path(args.runtime_catalog)
        catalog_bytes = catalog_path.read_bytes()
        rows = []
        for line in Path(args.results_jsonl).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("task result row must be an object")
                rows.append(row)
        result = verify_runtime_task_identity(
            task_id=args.task_id,
            failure_run_id=args.failure_run_id,
            runtime_queue=_json(args.runtime_queue),
            runtime_catalog=_json(catalog_path),
            runtime_catalog_bytes=catalog_bytes,
            admission=_json(args.admission),
            result_rows=rows,
            failure_run=_json(args.failure_run),
            failure_log=Path(args.failure_log).read_text(encoding="utf-8"),
            durable_state=_json(args.durable_state),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"Runtime task resume evidence blocked: {type(exc).__name__}: {exc}")
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
