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



def validate_run_local_test_policy_admission(
    policy_path: Path, results_path: Path, run_id: str
) -> str:
    """Verify the narrow one-file test policy before persisting its failure HOLD.

    This does not enable general autonomous execution. It only recognizes the
    explicit, run-bound test-only admission emitted by the workflow itself.
    """
    policy = _read_json(policy_path)
    lines = [line for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("run-local policy admission requires exactly one task result")
    try:
        row = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise ValueError("task result JSON is invalid") from exc
    if not isinstance(row, dict) or row.get("status") != "FAIL":
        raise ValueError("run-local policy admission requires an exact FAIL result")

    task_id = row.get("task_id")
    base_sha = row.get("base_sha")
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("run-local policy task identity is invalid")
    if not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha) or row.get("produced_sha") != base_sha:
        raise ValueError("run-local policy task SHA is invalid or changed")
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id):
        raise ValueError("run ID is invalid")

    if (
        policy.get("status") != "POLICY_ADMITTED"
        or policy.get("policy_version") != "test-only-append-v1"
        or policy.get("execution_scope") != "one_test_file_append_only"
        or type(policy.get("max_tasks_per_cycle")) is not int\n        or policy.get("max_tasks_per_cycle") != 1
        or policy.get("admitted_task_id") != task_id
        or policy.get("base_sha") != base_sha
        or policy.get("local_model_inference_verified") is not True
        or policy.get("durable_state_modified") is not False
        or policy.get("persistent_catalog_modified") is not False
        or policy.get("held_tasks_resumed") is not False
    ):
        raise ValueError("run-local test policy admission is missing or unsafe")

    allowed_path = policy.get("admitted_allowed_path")
    source_path = policy.get("admitted_source_path")
    source_function = policy.get("admitted_source_function")
    if (
        not isinstance(allowed_path, str)
        or not re.fullmatch(r"tests/test_[A-Za-z0-9_]+\.py", allowed_path)
        or not isinstance(source_path, str)
        or not re.fullmatch(r"scripts/[A-Za-z0-9_./-]+\.py", source_path)
        or ".." in source_path.split("/")
        or not isinstance(source_function, str)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", source_function)
    ):
        raise ValueError("run-local test policy paths or source identity are invalid")
    if not isinstance(policy.get("admitted_catalog_sha256"), str) or not _FINGERPRINT.fullmatch(policy["admitted_catalog_sha256"]):
        raise ValueError("run-local test policy catalog digest is invalid")

    approval = row.get("execution_approval")
    if not isinstance(approval, dict):
        raise ValueError("run-local execution approval is missing")
    if (
        approval.get("gate") != "PASS"
        or approval.get("execution_authorized") is not True
        or approval.get("scope") != "run_local_test_policy"
        or approval.get("reason_code") != "run_local_test_policy_admission"
        or approval.get("actor") != f"policy-admission-run-{run_id}"
        or approval.get("task_id") != task_id
        or approval.get("base_sha") != base_sha
        or approval.get("instruction_sha256") != row.get("instruction_sha256")
        or not isinstance(approval.get("instruction_sha256"), str)
        or not _FINGERPRINT.fullmatch(approval["instruction_sha256"])
        or not isinstance(approval.get("allowed_paths_sha256"), str)
        or not _FINGERPRINT.fullmatch(approval["allowed_paths_sha256"])
    ):
        raise ValueError("run-local execution approval does not match exact policy admission")
    consumption = approval.get("consumption")
    marker_ref = consumption.get("marker_ref") if isinstance(consumption, dict) else None
    if (
        not isinstance(consumption, dict)
        or consumption.get("gate") != "PASS"
        or consumption.get("reason_code") != "approval_consumed_once"
        or consumption.get("marker_sha") != base_sha
        or not isinstance(marker_ref, str)
        or not re.fullmatch(r"refs/heads/rsi-approval-consumed/[0-9a-f]{64}", marker_ref)
    ):
        raise ValueError("run-local approval consumption evidence is invalid")
    return task_id


def persist_failure_hold(durable_path: Path, recovery_path: Path, results_path: Path, *, verify_only: bool = False) -> str:
    durable = _read_json(durable_path)
    recovery = _read_json(recovery_path)
    task_id, incoming = _validated_failure(results_path, recovery)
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
    args = parser.parse_args()
    task_id = persist_failure_hold(
        args.durable_state, args.local_recovery_state, args.results, verify_only=args.verify_only
    )
    print(f"RECOVERY_AI_FAILURE_HOLD_{'VERIFIED' if args.verify_only else 'PERSISTED'}={task_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
