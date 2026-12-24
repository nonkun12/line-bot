"""Persist a Recovery AI HOLD from exact multi-lease worker failure receipts.

This bridge intentionally records unknown worker failures as human-review HOLDs.
It does not synthesize REA approval, Control Tower approval, or signed retry
admission. A later retry still requires independent evidence and a signed CAS
admission.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.loop_failure_codes import is_safe_failure_code
from scripts.recovery_ai import RecoveryStore


class MultiLeaseFailureHoldError(ValueError):
    """Multi-lease failure evidence cannot safely produce a Recovery AI HOLD."""


def _read_object(path: Path, reason: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise MultiLeaseFailureHoldError(reason) from None
    if not isinstance(value, dict):
        raise MultiLeaseFailureHoldError(reason)
    return value


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = handle.name
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def persist_multi_lease_failure_holds(
    *,
    durable_state_path: Path,
    local_recovery_state_path: Path,
    runtime_path: Path,
    receipts_path: Path,
    source_run_id: str,
    source_run_attempt: int,
    source_workflow_ref: str,
    base_sha: str,
    verify_only: bool = False,
) -> list[dict[str, Any]]:
    if (not isinstance(source_run_id, str) or not source_run_id.isdigit()
            or int(source_run_id) <= 0 or type(source_run_attempt) is not int
            or source_run_attempt <= 0):
        raise MultiLeaseFailureHoldError("source_run_identity_invalid")
    if (not isinstance(source_workflow_ref, str) or not source_workflow_ref
            or len(source_workflow_ref) > 300):
        raise MultiLeaseFailureHoldError("source_workflow_ref_invalid")
    if (not isinstance(base_sha, str) or len(base_sha) != 40
            or any(c not in "0123456789abcdef" for c in base_sha)):
        raise MultiLeaseFailureHoldError("source_base_sha_invalid")

    runtime = _read_object(runtime_path, "multi_lease_runtime_result_invalid")
    receipts_doc = _read_object(receipts_path, "multi_lease_receipts_invalid")
    if (runtime.get("status") != "FINISHED_WITH_ISOLATED_RESULTS"
            or type(runtime.get("claimed")) is not int
            or not 1 <= runtime["claimed"] <= 3
            or any(runtime.get(flag) is not False for flag in (
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"
            ))):
        raise MultiLeaseFailureHoldError("multi_lease_runtime_not_verified")
    workers = runtime.get("workers")
    receipts = receipts_doc.get("results")
    if not isinstance(workers, dict) or not isinstance(receipts, list):
        raise MultiLeaseFailureHoldError("multi_lease_worker_or_receipt_collection_invalid")

    failed_rows = []
    for task_id, worker in workers.items():
        if not isinstance(worker, dict):
            raise MultiLeaseFailureHoldError("worker_result_invalid")
        if worker.get("status") not in {"FAILED", "QUARANTINED"}:
            continue
        lease_id = worker.get("lease_id")
        if not isinstance(task_id, str) or not isinstance(lease_id, str):
            raise MultiLeaseFailureHoldError("failed_worker_identity_missing")
        matches = [
            row for row in receipts
            if isinstance(row, dict) and row.get("lease_id") == lease_id
        ]
        if len(matches) != 1:
            raise MultiLeaseFailureHoldError("failed_worker_receipt_missing_or_ambiguous")
        receipt = matches[0]
        if (
            receipt.get("task_id") != task_id
            or receipt.get("status") != "failed"
            or receipt.get("source_run_id") != source_run_id
            or receipt.get("source_run_attempt") != source_run_attempt
            or receipt.get("base_sha") != base_sha
            or receipt.get("evidence_sha256") is None
            or len(str(receipt.get("evidence_sha256"))) != 64
            or receipt.get("run_id") is None
        ):
            raise MultiLeaseFailureHoldError("failed_worker_receipt_provenance_mismatch")
        failure_code = worker.get("failure_reason_code")
        if failure_code is not None and not is_safe_failure_code(failure_code):
            raise MultiLeaseFailureHoldError("worker_failure_code_not_allowlisted")
        failed_rows.append((task_id, receipt, failure_code))

    if not failed_rows:
        raise MultiLeaseFailureHoldError("no_verified_failed_worker_receipts")
    if len(failed_rows) > 3 or len({row[0] for row in failed_rows}) != len(failed_rows):
        raise MultiLeaseFailureHoldError("failed_worker_set_ambiguous")

    local_state = _read_object(local_recovery_state_path, "local_recovery_state_invalid")
    if (local_state.get("schema_version") != 1
            or not isinstance(local_state.get("tasks"), dict)
            or "checkpoint" not in local_state):
        raise MultiLeaseFailureHoldError("local_recovery_state_schema_invalid")

    if verify_only:
        durable = _read_object(durable_state_path, "durable_loop_state_invalid")
        durable_recovery = durable.get("recovery_ai")
        if not isinstance(durable_recovery, dict):
            raise MultiLeaseFailureHoldError("durable_recovery_state_missing")
        for task_id, _receipt, _failure_code in failed_rows:
            expected = local_state["tasks"].get(task_id)
            actual = durable_recovery.get("tasks", {}).get(task_id)
            if not isinstance(expected, dict) or actual != expected or actual.get("held") is not True:
                raise MultiLeaseFailureHoldError("durable_worker_failure_hold_readback_mismatch")
        return [{"task_id": task_id, "status": "VERIFIED_HOLD"} for task_id, _, _ in failed_rows]

    recovery = RecoveryStore(local_recovery_state_path)
    persisted = []
    for task_id, receipt, failure_code in failed_rows:
        provenance = {
            "source_run_id": int(source_run_id),
            "source_run_attempt": source_run_attempt,
            "source_workflow_ref": source_workflow_ref,
            "result_status": "FAIL",
            "exit_code": 1,
            "failure_reason_sha256": receipt["evidence_sha256"],
            "base_sha": base_sha,
        }
        decision = recovery.record_failure(
            task_id,
            "unknown",
            failure_code=failure_code,
            failure_provenance=provenance,
        )
        state_after = _read_object(local_recovery_state_path, "local_recovery_state_invalid")
        record = state_after["tasks"].get(task_id)
        if (decision.action != "HOLD" or decision.requires_human is not True
                or not isinstance(record, dict) or record.get("held") is not True):
            raise MultiLeaseFailureHoldError("worker_failure_did_not_enter_human_hold")
        persisted.append({
            "task_id": task_id,
            "lease_id": receipt["lease_id"],
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "failure_evidence_sha256": receipt["evidence_sha256"],
            "recovery_action": decision.action,
            "hold_reason": decision.reason,
        })

    durable = _read_object(durable_state_path, "durable_loop_state_invalid")
    durable_recovery = durable.get("recovery_ai")
    if (not isinstance(durable_recovery, dict)
            or durable_recovery.get("schema_version") != 1
            or not isinstance(durable_recovery.get("tasks"), dict)
            or "checkpoint" not in durable_recovery):
        raise MultiLeaseFailureHoldError("durable_recovery_state_missing")
    local_after = _read_object(local_recovery_state_path, "local_recovery_state_invalid")
    for row in persisted:
        task_id = row["task_id"]
        incoming = local_after["tasks"].get(task_id)
        previous = durable_recovery["tasks"].get(task_id)
        if not isinstance(incoming, dict) or incoming.get("held") is not True:
            raise MultiLeaseFailureHoldError("local_worker_failure_hold_missing")
        if previous is not None:
            if not isinstance(previous, dict) or previous.get("held") is True and incoming.get("held") is not True:
                raise MultiLeaseFailureHoldError("existing_durable_hold_would_be_cleared")
            old_count, new_count = previous.get("consecutive_failures"), incoming.get("consecutive_failures")
            if type(old_count) is not int or type(new_count) is not int or new_count < old_count:
                raise MultiLeaseFailureHoldError("durable_failure_count_would_move_backwards")
        durable_recovery["tasks"][task_id] = dict(incoming)
    durable_recovery["state_updated_at"] = datetime.now(timezone.utc).isoformat()
    durable["recovery_ai"] = durable_recovery
    _atomic_write(durable_state_path, durable)
    return persisted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--local-recovery-state", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-workflow-ref", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    rows = persist_multi_lease_failure_holds(
        durable_state_path=args.durable_state,
        local_recovery_state_path=args.local_recovery_state,
        runtime_path=args.runtime,
        receipts_path=args.receipts,
        source_run_id=args.source_run_id,
        source_run_attempt=args.source_run_attempt,
        source_workflow_ref=args.source_workflow_ref,
        base_sha=args.base_sha,
        verify_only=args.verify_only,
    )
    print(json.dumps({"status": "VERIFIED" if args.verify_only else "PERSISTED", "records": rows}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
