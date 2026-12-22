"""Persist successful three-worker REA review HOLDs to the durable Recovery AI ledger."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class ThreeWorkerRecoveryStateError(ValueError):
    pass


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ThreeWorkerRecoveryStateError("three_worker_recovery_state_unreadable") from None
    if not isinstance(value, dict):
        raise ThreeWorkerRecoveryStateError("three_worker_recovery_state_invalid")
    return value


def _write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temp_name = handle.name
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        temp_name = None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _validated_tasks(local: dict[str, Any], finalizer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if finalizer.get("status") != "THREE_TASKS_VERIFIED_PENDING_HUMAN_REVIEW":
        raise ThreeWorkerRecoveryStateError("three_worker_rea_finalizer_status_invalid")
    for flag in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "recovery_ai_resume_authorized", "merge_deploy_authorized",
    ):
        if finalizer.get(flag) is not False:
            raise ThreeWorkerRecoveryStateError("three_worker_rea_authority_flag_not_false")
    results = finalizer.get("results")
    local_tasks = local.get("tasks")
    if (local.get("schema_version") != 1 or not isinstance(local_tasks, dict)
            or not isinstance(local.get("state_updated_at"), str)
            or not isinstance(results, list) or len(results) != 3):
        raise ThreeWorkerRecoveryStateError("three_worker_rea_result_set_invalid")
    selected: dict[str, dict[str, Any]] = {}
    for row in results:
        if not isinstance(row, dict) or not isinstance(row.get("task_id"), str):
            raise ThreeWorkerRecoveryStateError("three_worker_rea_task_identity_invalid")
        task_id = row["task_id"]
        if task_id in selected:
            raise ThreeWorkerRecoveryStateError("three_worker_rea_task_duplicated")
        record = local_tasks.get(task_id)
        verification = row.get("recovery_ai")
        if (not isinstance(record, dict) or record.get("held") is not True
                or record.get("last_decision_action") != "HOLD"
                or not isinstance(verification, dict)
                or record.get("independent_verification") != verification
                or verification.get("status") != "VERIFIED_PENDING_REVIEW"
                or verification.get("candidate_sha") != row.get("candidate_sha")
                or verification.get("candidate_branch") != row.get("candidate_branch")
                or verification.get("verification_run_id") != row.get("verification_run_id")
                or any(verification.get(flag) is not False for flag in (
                    "execution_authorized", "patch_authorized", "hold_clear_authorized",
                    "recovery_ai_resume_authorized", "merge_deploy_authorized",
                ))):
            raise ThreeWorkerRecoveryStateError("three_worker_rea_recovery_hold_mismatch")
        selected[task_id] = record
    return selected


def persist_three_worker_recovery_state(
    *, local_state_path: Path, finalizer_result_path: Path,
    durable_state_path: Path, verify_only: bool = False,
) -> list[str]:
    local = _read(local_state_path)
    finalizer = _read(finalizer_result_path)
    selected = _validated_tasks(local, finalizer)
    durable = _read(durable_state_path)
    recovery = durable.get("recovery_ai")
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery):
        raise ThreeWorkerRecoveryStateError("durable_recovery_ai_invalid")
    if verify_only:
        if recovery.get("state_updated_at") != local.get("state_updated_at"):
            raise ThreeWorkerRecoveryStateError("three_worker_rea_remote_timestamp_mismatch")
        for task_id, record in selected.items():
            if recovery["tasks"].get(task_id) != record:
                raise ThreeWorkerRecoveryStateError("three_worker_rea_remote_readback_mismatch")
        return sorted(selected)

    for task_id, record in selected.items():
        previous = recovery["tasks"].get(task_id)
        if isinstance(previous, dict) and previous.get("held") is True:
            old_verification = previous.get("independent_verification")
            new_verification = record.get("independent_verification")
            if old_verification not in (None, new_verification):
                raise ThreeWorkerRecoveryStateError("existing_independent_verification_conflict")
        recovery["tasks"][task_id] = dict(record)
    recovery["state_updated_at"] = local.get("state_updated_at")
    durable["recovery_ai"] = recovery
    _write(durable_state_path, durable)
    readback = _read(durable_state_path)
    for task_id, record in selected.items():
        if readback["recovery_ai"]["tasks"].get(task_id) != record:
            raise ThreeWorkerRecoveryStateError("three_worker_rea_durable_write_mismatch")
    return sorted(selected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-state", type=Path, required=True)
    parser.add_argument("--finalizer-result", type=Path, required=True)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    task_ids = persist_three_worker_recovery_state(
        local_state_path=args.local_state,
        finalizer_result_path=args.finalizer_result,
        durable_state_path=args.durable_state,
        verify_only=args.verify_only,
    )
    print("THREE_WORKER_REA_DURABLE_HOLD=" + ",".join(task_ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
