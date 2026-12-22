"""Persist only a verified Recovery AI HOLD after a failed task run.

This is deliberately narrower than the normal candidate-bearing state exporter:
it merges one task's already-recorded HOLD into the durable branch and cannot
clear a hold, authorize execution, or copy arbitrary run-local state.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.loop_failure_codes import failure_code_category, is_safe_failure_code

_SHA = re.compile(r"[0-9a-f]{40}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
_TASK_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON input: {path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path.name}")
    return value


def _validated_failure(results_path: Path, recovery: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    lines = [line for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("failure HOLD persistence requires exactly one task result")
    try:
        row = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise ValueError("task result JSON is invalid") from exc
    if not isinstance(row, dict) or row.get("status") != "FAIL":
        raise ValueError("task result is not an exact FAIL record")
    task_id = row.get("task_id")
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("task ID is invalid")
    if type(row.get("exit_code")) is not int or row["exit_code"] == 0:
        raise ValueError("failed task exit code is missing")
    if not isinstance(row.get("failure_reason"), str) or not row["failure_reason"]:
        raise ValueError("failure reason is missing")
    failure_code = row.get("failure_code")
    if failure_code is not None and not is_safe_failure_code(failure_code):
        raise ValueError("failure code is not allowlisted")
    if not isinstance(row.get("base_sha"), str) or not _SHA.fullmatch(row["base_sha"]):
        raise ValueError("base SHA is invalid")
    if not isinstance(row.get("produced_sha"), str) or not _SHA.fullmatch(row["produced_sha"]):
        raise ValueError("produced SHA is invalid")
    if not isinstance(row.get("run_nonce"), str) or not _NONCE.fullmatch(row["run_nonce"]):
        raise ValueError("run nonce is invalid")

    approval = row.get("execution_approval")
    if not isinstance(approval, dict) or approval.get("gate") != "PASS" or approval.get("execution_authorized") is not True:
        raise ValueError("failed task execution approval evidence is missing")
    if approval.get("task_id") != task_id or approval.get("base_sha") != row["base_sha"]:
        raise ValueError("execution approval identity mismatch")

    rea = row.get("rea")
    if (
        not isinstance(rea, dict) or rea.get("gate") != "PASS"
        or rea.get("mode") != "OBSERVE_ONLY" or rea.get("target_sha") != row["base_sha"]
        or any(rea.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
    ):
        raise ValueError("read-only REA evidence is missing or unsafe")

    control = row.get("control_tower")
    orchestration = control.get("orchestration") if isinstance(control, dict) else None
    if (
        not isinstance(control, dict) or control.get("recorded") is not True
        or not isinstance(orchestration, dict)
        or orchestration.get("phase") != "HOLD"
        or orchestration.get("next_action") != "HOLD_FOR_REVIEW"
        or orchestration.get("allow_continue") is not False
        or orchestration.get("task_id") != task_id
        or orchestration.get("repair_executed") is not False
    ):
        raise ValueError("Control Tower HOLD evidence is missing or unsafe")

    recovery_result = row.get("recovery_ai")
    decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
    if (
        not isinstance(recovery_result, dict) or recovery_result.get("recorded") is not True
        or recovery_result.get("status") != "FAIL" or not isinstance(decision, dict)
        or decision.get("action") != "HOLD" or decision.get("task_id") != task_id
        or decision.get("requires_human") is not True
        or not isinstance(decision.get("fingerprint"), str)
        or not _FINGERPRINT.fullmatch(decision["fingerprint"])
        or type(decision.get("consecutive_failures")) is not int
        or decision["consecutive_failures"] < 1
    ):
        raise ValueError("Recovery AI failure/HOLD evidence is missing")

    if recovery.get("schema_version") != 1 or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery:
        raise ValueError("local Recovery AI state schema is invalid")
    record = recovery["tasks"].get(task_id)
    if not isinstance(record, dict):
        raise ValueError("local Recovery AI HOLD does not match exact task result")
    stored_failure_code = record.get("last_failure_code")
    if failure_code is None:
        # A genuinely unclassified failure may be persisted only as an explicit
        # unknown-category HOLD, with no failure code on either side. This keeps
        # unknown runtime errors fail-closed without inventing a diagnosis.
        failure_code_matches = (
            "last_failure_code" not in record
            and record.get("last_category") == "unknown"
        )
    elif "last_failure_code" in record:
        failure_code_matches = stored_failure_code == failure_code
    else:
        # Legacy records may omit the code only when their stored category
        # agrees with the canonical category of the result's safe code.
        failure_code_matches = record.get("last_category") == failure_code_category(failure_code)
    if (
        record.get("held") is not True
        or record.get("last_decision_action") != "HOLD"
        or record.get("last_decision_reason") != decision.get("reason")
        or record.get("last_fingerprint") != decision.get("fingerprint")
        or not failure_code_matches
        or record.get("consecutive_failures") != decision.get("consecutive_failures")
        or record.get("hold_reason") != decision.get("reason")
        or not isinstance(record.get("fingerprints"), list)
        or not record["fingerprints"]
        or record["fingerprints"][-1] != decision.get("fingerprint")
    ):
        raise ValueError("local Recovery AI HOLD does not match exact task result")
    return task_id, record


def _source_failure_binding(path: Path, task_id: str) -> dict[str, Any]:
    package = _read_json(path)
    rows = package.get("source_failures")
    if package.get("schema_version") != 1 or not isinstance(rows, list):
        raise ValueError("three-worker source failure package schema is invalid")
    matches = [row for row in rows if isinstance(row, dict) and row.get("task_id") == task_id]
    if len(matches) != 1:
        raise ValueError("exactly one source failure binding is required for task")
    row = matches[0]
    required = (
        "repository", "source_workflow_path", "source_run_id", "source_run_attempt",
        "source_run_sha", "task_id", "worker_run_id", "lease_id", "queue_evidence_sha256",
    )
    if any(key not in row for key in required):
        raise ValueError("source failure binding is incomplete")
    if not isinstance(row["repository"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", row["repository"]):
        raise ValueError("source repository is invalid")
    if row["source_workflow_path"] != ".github/workflows/distributed-autonomous-loop.yml":
        raise ValueError("source workflow path is invalid")
    if not isinstance(row["source_run_id"], str) or not _RUN_ID.fullmatch(row["source_run_id"]):
        raise ValueError("source run ID is invalid")
    if type(row["source_run_attempt"]) is not int or row["source_run_attempt"] < 1:
        raise ValueError("source run attempt is invalid")
    if not isinstance(row["source_run_sha"], str) or not _SHA.fullmatch(row["source_run_sha"]):
        raise ValueError("source run SHA is invalid")
    if not isinstance(row["worker_run_id"], str) or row["worker_run_id"] != row["source_run_id"] + ":" + row["worker_run_id"].rsplit(":", 1)[-1]:
        raise ValueError("worker run identity is invalid")
    if row["worker_run_id"].rsplit(":", 1)[-1] not in {"1", "2", "3"}:
        raise ValueError("worker index is invalid")
    if not isinstance(row["lease_id"], str) or not _HEX64.fullmatch(row["lease_id"]):
        raise ValueError("lease ID is invalid")
    if not isinstance(row["queue_evidence_sha256"], str) or not _HEX64.fullmatch(row["queue_evidence_sha256"]):
        raise ValueError("queue evidence digest is invalid")
    return {"schema_version": 1, **{key: row[key] for key in required}}


def persist_failure_hold(
    durable_path: Path, recovery_path: Path, results_path: Path, *,
    verify_only: bool = False, source_failure_evidence_path: Path | None = None,
) -> str:
    durable = _read_json(durable_path)
    recovery = _read_json(recovery_path)
    task_id, incoming = _validated_failure(results_path, recovery)
    if source_failure_evidence_path is not None:
        incoming = dict(incoming)
        incoming["source_failure_evidence"] = _source_failure_binding(source_failure_evidence_path, task_id)
    durable_recovery = durable.get("recovery_ai")
    if (
        not isinstance(durable_recovery, dict)
        or durable_recovery.get("schema_version") != 1
        or not isinstance(durable_recovery.get("tasks"), dict)
        or "checkpoint" not in durable_recovery
    ):
        raise ValueError("durable Recovery AI state is missing or invalid")
    previous = durable_recovery["tasks"].get(task_id)
    if verify_only:
        if previous != incoming:
            raise ValueError("durable Recovery AI failure HOLD read-back mismatch")
        return task_id
    if previous is not None:
        if not isinstance(previous, dict):
            raise ValueError("existing durable task record is invalid")
        if previous.get("held") is True and incoming.get("held") is not True:
            raise ValueError("refusing to clear an existing durable HOLD")
        old_count = previous.get("consecutive_failures", 0)
        new_count = incoming.get("consecutive_failures", 0)
        if type(old_count) is not int or type(new_count) is not int or new_count < old_count:
            raise ValueError("Recovery AI failure count would move backwards")
        old_fingerprints = previous.get("fingerprints", [])
        new_fingerprints = incoming.get("fingerprints", [])
        if (not isinstance(old_fingerprints, list) or not all(isinstance(x, str) for x in old_fingerprints)
                or not isinstance(new_fingerprints, list) or not all(isinstance(x, str) for x in new_fingerprints)):
            raise ValueError("Recovery AI fingerprint history is invalid")
        retained = old_fingerprints[-19:]
        if retained and new_fingerprints[:-1][-len(retained):] != retained:
            raise ValueError("Recovery AI fingerprint history is not monotonic")
        for key in ("hold_reason", "hold_category", "resume_requires_review", "resumed_at"):
            if key in previous and incoming.get(key) != previous[key]:
                raise ValueError(f"Recovery AI metadata changed unexpectedly: {key}")

    durable_recovery["tasks"][task_id] = dict(incoming)
    durable_recovery["state_updated_at"] = datetime.now(timezone.utc).isoformat()
    durable["recovery_ai"] = durable_recovery
    durable_path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=durable_path.parent, delete=False) as handle:
            temp_name = handle.name
            json.dump(durable, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, durable_path)
        temp_name = None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
    return task_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--local-recovery-state", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--source-failure-evidence", type=Path)
    args = parser.parse_args()
    task_id = persist_failure_hold(
        args.durable_state, args.local_recovery_state, args.results, verify_only=args.verify_only,
        source_failure_evidence_path=args.source_failure_evidence
    )
    print(f"RECOVERY_AI_FAILURE_HOLD_{'VERIFIED' if args.verify_only else 'PERSISTED'}={task_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
