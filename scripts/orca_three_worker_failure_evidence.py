"""Validate the immutable evidence bundle from one exact three-worker Orca run."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


class ThreeWorkerEvidenceError(ValueError):
    """The three-worker source run cannot be independently attested."""


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ThreeWorkerEvidenceError("three_worker_evidence_json_invalid") from None
    if not isinstance(value, dict):
        raise ThreeWorkerEvidenceError("three_worker_evidence_root_invalid")
    return value


def validate_three_worker_bundle(
    root: Path, *, repository: str, source_run_id: str,
    source_run_attempt: int, source_run_sha: str,
    source_run_started_at: str, source_run_observed_at: str,
) -> dict[str, Any]:
    """Require three distinct worker receipts and canonical Recovery AI read-back."""
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
            or type(source_run_attempt) is not int or source_run_attempt < 1
            or not re.fullmatch(r"[0-9a-f]{40}", source_run_sha)):
        raise ThreeWorkerEvidenceError("three_worker_source_identity_invalid")

    try:
        started = datetime.fromisoformat(source_run_started_at.replace("Z", "+00:00"))
        completed = datetime.fromisoformat(source_run_observed_at.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise ThreeWorkerEvidenceError("three_worker_source_time_invalid") from None
    if started.tzinfo is None or completed.tzinfo is None or completed < started:
        raise ThreeWorkerEvidenceError("three_worker_source_time_invalid")

    results = _read(root / "orca-multi-lease-results.json")
    queue = _read(root / "orca-multi-lease-queue.json")
    local = _read(root / "recovery-ai-state.json")
    durable = _read(root / "recovery-ai-state-readback.json")
    if results.get("status") != "FINISHED_WITH_ISOLATED_RESULTS" or results.get("claimed") != 3:
        raise ThreeWorkerEvidenceError("three_worker_run_not_fully_claimed")
    workers = results.get("workers")
    receipts = queue.get("results")
    correlation_id = results.get("correlation_id")
    worker_slots = results.get("worker_slots")
    worker_run_ids_by_task = results.get("worker_run_ids_by_task")
    worker_run_attempts_by_task = results.get("worker_run_attempts_by_task")
    child_archive_sha256_by_task = results.get("child_archive_sha256_by_task")
    if (not isinstance(workers, dict) or len(workers) != 3 or not isinstance(receipts, list)
            or not isinstance(correlation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", correlation_id)
            or not isinstance(worker_slots, dict) or set(worker_slots) != set(workers)
            or set(worker_slots.values()) != {"1", "2", "3"}
            or not isinstance(worker_run_ids_by_task, dict) or set(worker_run_ids_by_task) != set(workers)
            or any(not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value)
                   for value in worker_run_ids_by_task.values())
            or not isinstance(worker_run_attempts_by_task, dict)
            or set(worker_run_attempts_by_task) != set(workers)
            or any(type(value) is not int or value < 1
                   for value in worker_run_attempts_by_task.values())
            or not isinstance(child_archive_sha256_by_task, dict)
            or set(child_archive_sha256_by_task) != set(workers)
            or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                   for value in child_archive_sha256_by_task.values())):
        raise ThreeWorkerEvidenceError("three_worker_batch_shape_invalid")
    if (local.get("schema_version") != 1 or not isinstance(local.get("tasks"), dict)
            or "checkpoint" not in local):
        raise ThreeWorkerEvidenceError("three_worker_local_recovery_snapshot_invalid")
    recovery = durable.get("recovery_ai")
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery):
        raise ThreeWorkerEvidenceError("three_worker_canonical_recovery_readback_invalid")
    expected_source_run = {
        "run_id": source_run_id,
        "run_attempt": source_run_attempt,
        "head_sha": source_run_sha,
    }
    has_failed_worker = any(
        isinstance(row, dict) and row.get("status") in {"FAILED", "QUARANTINED"}
        for row in workers.values()
    )
    # The canonical ledger is written only when there is failure evidence.
    # A clean three-worker batch must not fabricate a Recovery AI write merely
    # to stamp a parent run ID into an otherwise unchanged ledger.
    if has_failed_worker and recovery.get("last_source_run") != expected_source_run:
        raise ThreeWorkerEvidenceError("three_worker_readback_source_attempt_mismatch")
    if has_failed_worker:
        try:
            readback_updated = datetime.fromisoformat(
                str(recovery["state_updated_at"]).replace("Z", "+00:00")
            )
        except (KeyError, TypeError, ValueError):
            raise ThreeWorkerEvidenceError("three_worker_readback_timestamp_invalid") from None
        if readback_updated.tzinfo is None:
            raise ThreeWorkerEvidenceError("three_worker_readback_timestamp_invalid")
        # A failure record must have been durably written during this exact run.
        if (readback_updated < started - timedelta(minutes=5)
                or readback_updated > completed + timedelta(minutes=5)):
            raise ThreeWorkerEvidenceError("three_worker_readback_stale_or_future")

    worker_ids: list[str] = []
    task_ids = sorted(workers)
    for task_id in task_ids:
        row = workers[task_id]
        if not isinstance(row, dict):
            raise ThreeWorkerEvidenceError("three_worker_result_row_invalid")
        lease_id = row.get("lease_id")
        worker_run_id = row.get("run_id")
        if (not isinstance(lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", lease_id)
                or worker_run_id != worker_run_ids_by_task.get(task_id)
                or row.get("run_attempt") != worker_run_attempts_by_task.get(task_id)
                or row.get("child_archive_sha256") != child_archive_sha256_by_task.get(task_id)
                or row.get("slot") != worker_slots.get(task_id)):

            raise ThreeWorkerEvidenceError("three_worker_lease_identity_invalid")
        matches = [
            item for item in receipts if isinstance(item, dict)
            and item.get("task_id") == task_id and item.get("lease_id") == lease_id
            and item.get("base_sha") == source_run_sha
            and isinstance(item.get("run_id"), str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", item.get("run_id"))
            and item.get("run_id") == worker_run_id
            and item.get("status") in {"completed", "failed"}
        ]
        if len(matches) != 1:
            raise ThreeWorkerEvidenceError("three_worker_queue_receipt_missing_or_ambiguous")
        receipt = matches[0]
        worker_ids.append(receipt["run_id"])
        status = row.get("status")
        if status == "FAILED" or status == "QUARANTINED":
            record = recovery["tasks"].get(task_id)
            binding = record.get("source_failure_evidence") if isinstance(record, dict) else None
            digest = receipt.get("evidence_sha256")
            worker_receipt = binding.get("worker_receipt") if isinstance(binding, dict) else None
            evidence_bundle = binding.get("evidence_bundle") if isinstance(binding, dict) else None
            worker_receipt_digest = (
                hashlib.sha256(json.dumps(
                    worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest()
                if isinstance(worker_receipt, dict) else None
            )
            evidence_bundle_digest = (
                hashlib.sha256(json.dumps(
                    evidence_bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest()
                if isinstance(evidence_bundle, dict) else None
            )
            local_record = local["tasks"].get(task_id)
            durable_record = recovery["tasks"].get(task_id)
            durable_without_binding = (
                {key: value for key, value in durable_record.items() if key != "source_failure_evidence"}
                if isinstance(durable_record, dict) else None
            )
            if (receipt.get("status") != "failed" or not isinstance(binding, dict)
                    or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or binding.get("task_id") != task_id
                    or binding.get("base_sha") != source_run_sha
                    or binding.get("lease_id") != lease_id
                    or binding.get("run_id") != receipt["run_id"]
                    or binding.get("queue_evidence_sha256") != digest
                    or binding.get("worker_receipt_sha256") != digest
                    or worker_receipt_digest != digest
                    or binding.get("evidence_bundle_sha256") != evidence_bundle_digest
                    or not isinstance(local_record, dict)
                    or local_record != durable_without_binding):
                raise ThreeWorkerEvidenceError("three_worker_recovery_failure_readback_mismatch")
        elif status == "REVIEW_PENDING":
            if receipt.get("status") != "completed":
                raise ThreeWorkerEvidenceError("three_worker_completion_receipt_mismatch")
        else:
            raise ThreeWorkerEvidenceError("three_worker_result_not_terminal")
    if (len(set(worker_ids)) != 3 or any(
            not re.fullmatch(r"[1-9][0-9]{0,19}", value) for value in worker_ids)):
        raise ThreeWorkerEvidenceError("three_worker_run_id_set_invalid")

    names = (
        "orca-multi-lease-results.json",
        "orca-multi-lease-queue.json",
        "recovery-ai-state.json",
        "recovery-ai-state-readback.json",
    )
    manifest = {
        "schema_version": 1,
        "source_repository": repository,
        "source_run_id": int(source_run_id),
        "source_run_attempt": source_run_attempt,
        "source_workflow_name": "Orca Three-Worker Goal Runtime",
        "source_workflow_path": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_run_branch": "main",
        "source_run_sha": source_run_sha,
        "source_run_started_at": source_run_started_at,
        "source_run_observed_at": source_run_observed_at,
        "task_ids": task_ids,
        "worker_run_ids": sorted(worker_ids),
        "worker_run_ids_by_task": dict(sorted(worker_run_ids_by_task.items())),
        "worker_run_attempts_by_task": dict(sorted(worker_run_attempts_by_task.items())),
        "child_archive_sha256_by_task": dict(sorted(child_archive_sha256_by_task.items())),
        "worker_slots": dict(sorted(worker_slots.items())),
        "correlation_id": correlation_id,
        "subjects": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in names
        },
    }
    (root / "orca-three-worker-failure-evidence-manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-run-sha", required=True)
    parser.add_argument("--source-run-started-at", required=True)
    parser.add_argument("--source-run-observed-at", required=True)
    args = parser.parse_args()
    manifest = validate_three_worker_bundle(
        args.evidence_dir, repository=args.repository,
        source_run_id=args.source_run_id,
        source_run_attempt=args.source_run_attempt,
        source_run_sha=args.source_run_sha,
        source_run_started_at=args.source_run_started_at,
        source_run_observed_at=args.source_run_observed_at,
    )
    print("ORCA_THREE_WORKER_FAILURE_EVIDENCE_VALIDATED=" + ",".join(manifest["task_ids"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
