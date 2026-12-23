"""Reconcile three verified child artifacts into the parent Recovery AI evidence files."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


class ChildBatchReconcileError(ValueError):
    """The three child results cannot be merged without ambiguity."""


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ChildBatchReconcileError("child_batch_input_json_invalid") from None
    if not isinstance(value, dict):
        raise ChildBatchReconcileError("child_batch_input_root_invalid")
    return value


def reconcile_child_batch(
    batch: dict[str, Any], *, recovery_state_path: Path,
    results_path: Path, queue_path: Path, summary_path: Path,
) -> dict[str, Any]:
    if (not isinstance(batch, dict) or batch.get("schema_version") != 1
            or not isinstance(batch.get("head_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", batch["head_sha"])
            or not isinstance(batch.get("correlation_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", batch["correlation_id"])
            or not isinstance(batch.get("children"), dict)
            or set(batch["children"]) != {"1", "2", "3"}
            or not isinstance(batch.get("leases_by_slot"), dict)
            or set(batch["leases_by_slot"]) != {"1", "2", "3"}):
        raise ChildBatchReconcileError("child_batch_shape_invalid")
    baseline = _read(recovery_state_path)
    if (baseline.get("schema_version") != 1 or not isinstance(baseline.get("tasks"), dict)
            or "checkpoint" not in baseline):
        raise ChildBatchReconcileError("child_batch_recovery_baseline_invalid")

    run_ids: list[str] = []
    task_ids: list[str] = []
    receipts: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    workers: dict[str, dict[str, Any]] = {}
    merged = json.loads(json.dumps(baseline))
    for slot in ("1", "2", "3"):
        child = batch["children"][slot]
        if not isinstance(child, dict):
            raise ChildBatchReconcileError("child_batch_worker_row_invalid")
        run_id, task_id, lease_id = child.get("run_id"), child.get("task_id"), child.get("lease_id")
        if (not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
                or not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", task_id)
                or not isinstance(lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", lease_id)):
            raise ChildBatchReconcileError("child_batch_worker_identity_invalid")
        evidence_bundle_sha256 = child.get("evidence_bundle_sha256")
        if (not isinstance(evidence_bundle_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", evidence_bundle_sha256)):
            raise ChildBatchReconcileError("child_batch_evidence_bundle_digest_invalid")
        parent_lease = batch["leases_by_slot"][slot]
        if (not isinstance(parent_lease, dict)
                or parent_lease.get("run_id") != run_id
                or parent_lease.get("task_id") != task_id
                or parent_lease.get("lease_id") != lease_id
                or parent_lease.get("base_sha") != batch["head_sha"]
                or parent_lease.get("owner") != "github-actions:orca-independent-worker"):
            raise ChildBatchReconcileError("child_batch_parent_lease_binding_mismatch")
        run_ids.append(run_id)
        task_ids.append(task_id)
        receipt = child.get("queue_receipt")
        if (not isinstance(receipt, dict) or receipt.get("task_id") != task_id
                or receipt.get("lease_id") != lease_id or receipt.get("run_id") != run_id
                or receipt.get("base_sha") != batch["head_sha"]
                or receipt.get("status") not in {"completed", "failed"}
                or not isinstance(receipt.get("evidence_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["evidence_sha256"])):
            raise ChildBatchReconcileError("child_batch_queue_receipt_mismatch")
        receipts.append(receipt)
        status = child.get("worker_status")
        child_recovery = child.get("recovery_ai_state")
        if (not isinstance(child_recovery, dict)
                or child_recovery.get("schema_version") != 1
                or not isinstance(child_recovery.get("tasks"), dict)
                or "checkpoint" not in child_recovery
                or child_recovery.get("checkpoint") != baseline.get("checkpoint")
                or set(child_recovery["tasks"]) - set(baseline["tasks"]) - {task_id}
                or any(child_recovery["tasks"].get(key) != value
                       for key, value in baseline["tasks"].items() if key != task_id)):
            raise ChildBatchReconcileError("child_batch_recovery_snapshot_drift")
        if status == "FAILED":
            row = child.get("worker_result")
            worker_receipt = child.get("worker_receipt")
            if (receipt["status"] != "failed" or not isinstance(row, dict)
                    or row.get("task_id") != task_id or row.get("status") not in {"FAIL", "TIMEOUT"}
                    or row.get("base_sha") != batch["head_sha"]
                    or not isinstance(worker_receipt, dict)
                    or worker_receipt.get("task_id") != task_id
                    or worker_receipt.get("base_sha") != batch["head_sha"]
                    or not isinstance(child_recovery, dict)
                    or not isinstance(child_recovery.get("tasks"), dict)
                    or task_id not in child_recovery["tasks"]):
                raise ChildBatchReconcileError("child_batch_failure_evidence_incomplete")
            lease = row.get("orca_lease")
            digest = hashlib.sha256(json.dumps(
                worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            if (not isinstance(lease, dict) or lease.get("run_id") != run_id
                    or lease.get("lease_id") != lease_id
                    or receipt.get("evidence_sha256") != digest):
                raise ChildBatchReconcileError("child_batch_failure_receipt_binding_mismatch")
            merged["tasks"][task_id] = child_recovery["tasks"][task_id]
            failure_row = dict(row)
            failure_row["worker_receipt"] = worker_receipt
            failures.append(failure_row)
        elif status == "REVIEW_PENDING":
            if (receipt["status"] != "completed"
                    or child_recovery["tasks"].get(task_id) != baseline["tasks"].get(task_id)):
                raise ChildBatchReconcileError("child_batch_completion_receipt_or_recovery_mismatch")
        else:
            raise ChildBatchReconcileError("child_batch_worker_not_terminal")
        run_attempt = child.get("run_attempt")
        if type(run_attempt) is not int or run_attempt < 1:
            raise ChildBatchReconcileError("child_batch_run_attempt_invalid")
        workers[task_id] = {
            "status": status, "run_id": run_id, "run_attempt": run_attempt,
            "lease_id": lease_id, "queue_status": receipt["status"], "slot": slot,
            "evidence_bundle_sha256": evidence_bundle_sha256,
        }
    if len(set(run_ids)) != 3 or len(set(task_ids)) != 3:
        raise ChildBatchReconcileError("child_batch_identity_reused")

    results_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in failures),
        encoding="utf-8",
    )
    queue_path.write_text(
        json.dumps({"results": receipts}, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    recovery_state_path.write_text(
        json.dumps(merged, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    summary = {
        "status": "FINISHED_WITH_ISOLATED_RESULTS", "claimed": 3,
        "workers": workers, "worker_run_ids": sorted(run_ids),
        "worker_run_ids_by_task": {task_id: row["run_id"] for task_id, row in workers.items()},
        "worker_run_attempts_by_task": {task_id: row["run_attempt"] for task_id, row in workers.items()},
        "worker_evidence_bundle_sha256_by_task": {
            task_id: row["evidence_bundle_sha256"] for task_id, row in workers.items()
        },
        "worker_slots": {task_id: row["slot"] for task_id, row in workers.items()},
        "correlation_id": batch["correlation_id"],
        "task_ids": sorted(task_ids), "failed_count": len(failures),
        "execution_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--recovery-state", type=Path, required=True)
    parser.add_argument("--results", type=Path, default=Path("/tmp/minimal-autonomous-loop.jsonl"))
    parser.add_argument("--queue", type=Path, default=Path("/tmp/orca-multi-lease-queue.json"))
    parser.add_argument("--summary", type=Path, default=Path("/tmp/orca-multi-lease-results.json"))
    args = parser.parse_args()
    summary = reconcile_child_batch(
        _read(args.batch), recovery_state_path=args.recovery_state,
        results_path=args.results, queue_path=args.queue, summary_path=args.summary,
    )
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
