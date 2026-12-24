"""Persist fail-closed Recovery AI HOLDs from exact multi-lease worker receipts.

This records worker failures for human review only. It does not claim REA
verification, synthesize Control Tower approval, consume a retry signature,
dispatch work, clear HOLD, apply patches, merge, or deploy.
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

from core.loop_failure_codes import is_safe_failure_code
from scripts.recovery_ai import RecoveryStore


class MultiLeaseFailureHoldError(ValueError):
    pass


def _read(path: Path, code: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise MultiLeaseFailureHoldError(code) from None
    if not isinstance(value, dict):
        raise MultiLeaseFailureHoldError(code)
    return value


def _write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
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


def _failure_rows(runtime: dict, receipts_doc: dict, *, run_id: str, attempt: int, base_sha: str):
    if (runtime.get("status") != "FINISHED_WITH_ISOLATED_RESULTS"
            or type(runtime.get("claimed")) is not int
            or not 1 <= runtime["claimed"] <= 3
            or any(runtime.get(k) is not False for k in (
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"
            ))):
        raise MultiLeaseFailureHoldError("runtime_result_not_verified")
    workers, receipts = runtime.get("workers"), receipts_doc.get("results")
    if not isinstance(workers, dict) or len(workers) != runtime["claimed"] or not isinstance(receipts, list):
        raise MultiLeaseFailureHoldError("worker_or_receipt_collection_invalid")
    rows = []
    for task_id, worker in workers.items():
        if not isinstance(worker, dict):
            raise MultiLeaseFailureHoldError("worker_result_invalid")
        if worker.get("status") not in {"FAILED", "QUARANTINED"}:
            continue
        lease_id = worker.get("lease_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
            raise MultiLeaseFailureHoldError("failed_worker_task_id_invalid")
        if not isinstance(lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", lease_id):
            raise MultiLeaseFailureHoldError("failed_worker_lease_id_invalid")
        found = [r for r in receipts if isinstance(r, dict) and r.get("lease_id") == lease_id]
        if len(found) != 1:
            raise MultiLeaseFailureHoldError("failed_worker_receipt_missing_or_ambiguous")
        receipt = found[0]
        digest = receipt.get("evidence_sha256")
        run_identity = receipt.get("run_id")
        if (receipt.get("task_id") != task_id or receipt.get("status") != "failed"
                or receipt.get("source_run_id") != run_id
                or receipt.get("source_run_attempt") != attempt
                or receipt.get("base_sha") != base_sha
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not isinstance(run_identity, str)
                or not re.fullmatch(re.escape(run_id) + r":[123]", run_identity)):
            raise MultiLeaseFailureHoldError("failed_worker_receipt_provenance_mismatch")
        failure_code = worker.get("failure_reason_code")
        # Runtime exception labels are diagnostic hints, not trusted failure
        # taxonomy. Persist only canonical allowlisted codes; unknown labels
        # are discarded and Recovery AI records an unclassified human HOLD.
        if not is_safe_failure_code(failure_code):
            failure_code = None
        rows.append((task_id, receipt, failure_code))
    if not rows:
        raise MultiLeaseFailureHoldError("no_failed_worker_receipts")
    if len({task_id for task_id, _, _ in rows}) != len(rows):
        raise MultiLeaseFailureHoldError("failed_worker_set_ambiguous")
    return rows


def persist_multi_lease_failure_holds(
    *, durable_state_path: Path, local_recovery_state_path: Path,
    runtime_path: Path, receipts_path: Path, source_run_id: str,
    source_run_attempt: int, source_workflow_ref: str, source_repository: str,
    base_sha: str, verify_only: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(source_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id):
        raise MultiLeaseFailureHoldError("source_run_id_invalid")
    if type(source_run_attempt) is not int or source_run_attempt <= 0:
        raise MultiLeaseFailureHoldError("source_run_attempt_invalid")
    if not isinstance(source_repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source_repository):
        raise MultiLeaseFailureHoldError("source_repository_invalid")
    expected_workflow_prefix = source_repository + "/.github/workflows/distributed-autonomous-loop.yml@"
    if (not isinstance(source_workflow_ref, str)
            or not source_workflow_ref.startswith(expected_workflow_prefix)
            or len(source_workflow_ref) > 300):
        raise MultiLeaseFailureHoldError("source_workflow_ref_invalid")
    if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        raise MultiLeaseFailureHoldError("source_base_sha_invalid")

    runtime = _read(runtime_path, "runtime_json_invalid")
    receipts_doc = _read(receipts_path, "receipt_json_invalid")
    rows = _failure_rows(
        runtime, receipts_doc, run_id=source_run_id,
        attempt=source_run_attempt, base_sha=base_sha,
    )
    durable = _read(durable_state_path, "durable_state_invalid")
    durable_recovery = durable.get("recovery_ai")
    if (not isinstance(durable_recovery, dict)
            or durable_recovery.get("schema_version") != 1
            or not isinstance(durable_recovery.get("tasks"), dict)
            or "checkpoint" not in durable_recovery):
        raise MultiLeaseFailureHoldError("durable_recovery_state_missing")
    local = _read(local_recovery_state_path, "local_recovery_state_invalid")
    if (local.get("schema_version") != 1 or not isinstance(local.get("tasks"), dict)
            or "checkpoint" not in local):
        raise MultiLeaseFailureHoldError("local_recovery_state_schema_invalid")

    if verify_only:
        verified = []
        for task_id, _receipt, _failure_code in rows:
            expected = local["tasks"].get(task_id)
            actual = durable_recovery["tasks"].get(task_id)
            if not isinstance(expected, dict) or actual != expected or actual.get("held") is not True:
                raise MultiLeaseFailureHoldError("durable_failure_hold_readback_mismatch")
            verified.append({"task_id": task_id, "status": "VERIFIED_HOLD"})
        return verified

    # Evaluate the whole failed-worker batch against a temporary RecoveryStore
    # copy. A later invalid worker cannot leave a partial local HOLD update.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=local_recovery_state_path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        json.dump(local, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
    persisted = []
    try:
        store = RecoveryStore(temp_path)
        for task_id, receipt, failure_code in rows:
            provenance = {
                "source_run_id": int(source_run_id),
                "source_run_attempt": source_run_attempt,
                "source_workflow_ref": source_workflow_ref,
                "source_repository": source_repository,
                "result_status": "FAIL",
                "failure_reason_sha256": receipt["evidence_sha256"],
                "base_sha": base_sha,
                "lease_id": receipt["lease_id"],
                **({"failure_code": failure_code} if failure_code is not None else {}),
            }
            # Keep the Recovery category explicitly unknown so this path always
            # requires a human. A safe code is retained only as provenance; it
            # must not make this bridge auto-retry or auto-repair.
            decision = store.record_failure(
                task_id, "unknown", failure_code=None,
                failure_provenance=provenance,
            )
            updated = _read(temp_path, "temporary_recovery_state_invalid")
            record = updated["tasks"].get(task_id)
            if decision.action != "HOLD" or decision.requires_human is not True or not isinstance(record, dict) or record.get("held") is not True:
                raise MultiLeaseFailureHoldError("worker_failure_not_held_for_human_review")
            previous = durable_recovery["tasks"].get(task_id)
            if previous is not None:
                if not isinstance(previous, dict):
                    raise MultiLeaseFailureHoldError("durable_failure_record_invalid")
                old_count, new_count = previous.get("consecutive_failures"), record.get("consecutive_failures")
                if (previous.get("held") is True and record.get("held") is not True
                        or type(old_count) is not int or type(new_count) is not int or new_count < old_count):
                    raise MultiLeaseFailureHoldError("durable_failure_history_not_monotonic")
            durable_recovery["tasks"][task_id] = dict(record)
            persisted.append({
                "task_id": task_id, "lease_id": receipt["lease_id"],
                "failure_evidence_sha256": receipt["evidence_sha256"],
                "recovery_action": decision.action, "hold_reason": decision.reason,
            })
        updated_local = _read(temp_path, "temporary_recovery_state_invalid")
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass

    durable_recovery["state_updated_at"] = datetime.now(timezone.utc).isoformat()
    durable["recovery_ai"] = durable_recovery
    _write(durable_state_path, durable)
    _write(local_recovery_state_path, updated_local)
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
    parser.add_argument("--source-repository", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    records = persist_multi_lease_failure_holds(
        durable_state_path=args.durable_state,
        local_recovery_state_path=args.local_recovery_state,
        runtime_path=args.runtime, receipts_path=args.receipts,
        source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
        source_workflow_ref=args.source_workflow_ref, source_repository=args.source_repository,
        base_sha=args.base_sha, verify_only=args.verify_only,
    )
    print(json.dumps({"status": "VERIFIED" if args.verify_only else "PERSISTED", "records": records}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
