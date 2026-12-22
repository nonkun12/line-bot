"""Persist exact three-worker failures as non-retryable Recovery AI HOLD records."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any

from scripts.recovery_ai import RecoveryStore

_SHA = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_RUN = re.compile(r"[1-9][0-9]{0,19}")
_STATE_MAX_AGE = timedelta(minutes=5)
_STATE_FUTURE_SKEW = timedelta(seconds=120)


def _validate_fresh_state_timestamp(value: Any, *, now: datetime | None = None) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ThreeWorkerHoldError("recovery_state_timestamp_missing")
    try:
        updated = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ThreeWorkerHoldError("recovery_state_timestamp_invalid") from None
    if updated.tzinfo is None or updated.utcoffset() is None:
        raise ThreeWorkerHoldError("recovery_state_timestamp_timezone_missing")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ThreeWorkerHoldError("recovery_clock_timezone_missing")
    age = current.astimezone(timezone.utc) - updated.astimezone(timezone.utc)
    if age < -_STATE_FUTURE_SKEW:
        raise ThreeWorkerHoldError("recovery_state_timestamp_in_future")
    if age > _STATE_MAX_AGE:
        raise ThreeWorkerHoldError("recovery_state_timestamp_stale")
    return updated


class ThreeWorkerHoldError(ValueError):
    pass


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ThreeWorkerHoldError("three_worker_evidence_unreadable") from None
    if not isinstance(value, dict):
        raise ThreeWorkerHoldError("three_worker_evidence_root_invalid")
    return value


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            name = handle.name
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        name = None
    finally:
        if name:
            try:
                os.unlink(name)
            except OSError:
                pass


def persist_three_worker_failure_holds(
    *, runtime_results_path: Path, queue_path: Path, bindings_path: Path,
    local_state_path: Path, durable_state_path: Path, repository: str,
    source_run_id: str, source_run_attempt: int, source_run_sha: str,
) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ThreeWorkerHoldError("source_repository_invalid")
    if not _RUN.fullmatch(source_run_id) or type(source_run_attempt) is not int or source_run_attempt < 1:
        raise ThreeWorkerHoldError("source_run_identity_invalid")
    if not _SHA.fullmatch(source_run_sha):
        raise ThreeWorkerHoldError("source_run_sha_invalid")

    runtime = _read(runtime_results_path)
    queue = _read(queue_path)
    bindings = _read(bindings_path)
    workers = runtime.get("workers")
    receipts = queue.get("results")
    source_rows = bindings.get("source_failures")
    unbound_rows = bindings.get("unbound_failures", [])
    review_rows = bindings.get("review_holds", [])
    if runtime.get("status") != "FINISHED_WITH_ISOLATED_RESULTS" or not isinstance(workers, dict):
        raise ThreeWorkerHoldError("runtime_result_invalid")
    if any(runtime.get(flag) is not False for flag in (
        "execution_authorized", "patch_authorized", "merge_deploy_authorized",
    )):
        raise ThreeWorkerHoldError("runtime_authority_flag_not_false")
    if (not isinstance(receipts, list) or bindings.get("schema_version") != 1
            or not isinstance(source_rows, list) or not isinstance(unbound_rows, list)
            or not isinstance(review_rows, list)):
        raise ThreeWorkerHoldError("failure_evidence_schema_invalid")

    durable = _read(durable_state_path)
    recovery = durable.get("recovery_ai")
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery):
        raise ThreeWorkerHoldError("durable_recovery_ai_invalid")
    local = {
        "schema_version": 1,
        "tasks": dict(recovery["tasks"]),
        "checkpoint": recovery.get("checkpoint"),
        **({"state_updated_at": recovery["state_updated_at"]} if isinstance(recovery.get("state_updated_at"), str) else {}),
    }
    _atomic_write(local_state_path, local)
    store = RecoveryStore(local_state_path)
    persisted: list[str] = []
    seen: set[str] = set()

    all_rows = (
        [(row, "bound") for row in source_rows]
        + [(row, "unbound") for row in unbound_rows]
        + [(row, "review") for row in review_rows]
    )
    for binding, kind in all_rows:
        is_bound = kind == "bound"
        is_review = kind == "review"
        if not isinstance(binding, dict):
            raise ThreeWorkerHoldError("failure_binding_invalid")
        task_id = binding.get("task_id")
        if not isinstance(task_id, str) or task_id in seen:
            raise ThreeWorkerHoldError("failure_binding_task_ambiguous")
        seen.add(task_id)
        expected = {
            "schema_version": 1,
            "repository": repository,
            "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "source_run_sha": source_run_sha,
            "task_id": task_id,
        }
        if any(binding.get(key) != value for key, value in expected.items()):
            raise ThreeWorkerHoldError("failure_binding_source_mismatch")
        worker_id = binding.get("worker_run_id")
        match = re.fullmatch(re.escape(source_run_id) + r":([1-3])", worker_id) if isinstance(worker_id, str) else None
        lease_id = binding.get("lease_id")
        digest = binding.get("queue_evidence_sha256")
        if not match or not isinstance(lease_id, str) or not _HEX64.fullmatch(lease_id):
            raise ThreeWorkerHoldError("failure_binding_identity_invalid")
        if is_bound and (not isinstance(digest, str) or not _HEX64.fullmatch(digest)):
            raise ThreeWorkerHoldError("failure_binding_digest_invalid")
        if kind == "unbound" and binding.get("reason_code") != "missing_or_mismatched_queue_receipt":
            raise ThreeWorkerHoldError("unbound_failure_reason_invalid")
        if is_review and binding.get("reason_code") != "provisional_rea_pending_review":
            raise ThreeWorkerHoldError("review_hold_reason_invalid")

        worker = workers.get(task_id)
        if is_review:
            if (not isinstance(worker, dict) or worker.get("status") != "PROVISIONAL_PENDING_REA"
                    or worker.get("lease_id") != lease_id or worker.get("worker_run_id") != worker_id):
                raise ThreeWorkerHoldError("runtime_review_hold_binding_mismatch")
            candidate_sha = binding.get("candidate_sha")
            run_nonce = binding.get("run_nonce")
            patch_sha256 = binding.get("patch_sha256")
            if (not isinstance(candidate_sha, str) or not _SHA.fullmatch(candidate_sha)
                    or worker.get("produced_sha") != candidate_sha
                    or not isinstance(run_nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", run_nonce)
                    or worker.get("run_nonce") != run_nonce
                    or not isinstance(patch_sha256, str) or not _HEX64.fullmatch(patch_sha256)
                    or worker.get("patch_sha256") != patch_sha256):
                raise ThreeWorkerHoldError("provisional_rea_evidence_mismatch")
            review_provenance = {
                "source_run_id": int(source_run_id),
                "source_run_attempt": source_run_attempt,
                "source_workflow_ref": ".github/workflows/distributed-autonomous-loop.yml@refs/heads/main",
                "base_sha": source_run_sha,
                "worker_run_id": worker_id,
                "lease_id": lease_id,
                "candidate_sha": candidate_sha,
                "run_nonce": run_nonce,
                "patch_sha256": patch_sha256,
            }
        else:
            if (not isinstance(worker, dict) or worker.get("status") not in {"FAILED", "QUARANTINED"}
                    or worker.get("lease_id") != lease_id or worker.get("worker_run_id") != worker_id):
                raise ThreeWorkerHoldError("runtime_failure_binding_mismatch")
            matches = [
                row for row in receipts
                if isinstance(row, dict) and row.get("task_id") == task_id
                and row.get("status") == "failed" and row.get("lease_id") == lease_id
                and row.get("run_id") == worker_id and row.get("base_sha") == source_run_sha
                and row.get("evidence_sha256") == digest
            ]
            if is_bound and len(matches) != 1:
                raise ThreeWorkerHoldError("durable_queue_receipt_mismatch")
            reason_code = worker.get("failure_reason_code", "unclassified")
            if kind == "unbound":
                reason_code = "missing_or_mismatched_queue_receipt:" + str(reason_code)
            reason_digest = hashlib.sha256(str(reason_code).encode("utf-8")).hexdigest()

        previous_durable = recovery["tasks"].get(task_id)
        expected_binding = ({key: binding[key] for key in (
            "schema_version", "repository", "source_workflow_path", "source_run_id",
            "source_run_attempt", "source_run_sha", "task_id", "worker_run_id",
            "lease_id", "queue_evidence_sha256",
        )} if is_bound else None)
        if isinstance(previous_durable, dict) and previous_durable.get("held") is True:
            old_binding = previous_durable.get("source_failure_evidence")
            if old_binding == expected_binding and expected_binding is not None:
                persisted.append(task_id)
                continue
            old_review = previous_durable.get("review_hold_provenance")
            if is_review and old_review == review_provenance:
                persisted.append(task_id)
                continue
            old_provenance = previous_durable.get("failure_provenance")
            if kind == "unbound" and isinstance(old_provenance, dict) and (
                old_provenance.get("source_run_id") == int(source_run_id)
                and old_provenance.get("source_run_attempt") == source_run_attempt
                and old_provenance.get("base_sha") == source_run_sha
            ):
                persisted.append(task_id)
                continue
            if old_binding is not None or expected_binding is not None or old_review is not None or is_review:
                raise ThreeWorkerHoldError("existing_durable_hold_binding_conflict")

        if is_review:
            store.record_review_hold(task_id, "provisional_rea_pending_review", provenance=review_provenance)
        else:
            decision = store.record_failure(
                task_id, "unknown",
                failure_provenance={
                    "source_run_id": int(source_run_id),
                    "source_run_attempt": source_run_attempt,
                    "source_workflow_ref": ".github/workflows/distributed-autonomous-loop.yml@refs/heads/main",
                    "result_status": "FAIL",
                    "exit_code": 1,
                    "failure_reason_sha256": reason_digest,
                    "base_sha": source_run_sha,
                },
            )
            if decision.action != "HOLD" or decision.requires_human is not True:
                raise ThreeWorkerHoldError("unknown_worker_failure_did_not_hold")
        local_after = _read(local_state_path)
        _validate_fresh_state_timestamp(local_after.get("state_updated_at"))
        record = local_after["tasks"].get(task_id)
        if not isinstance(record, dict) or record.get("held") is not True or record.get("last_decision_action") != "HOLD":
            raise ThreeWorkerHoldError("local_recovery_hold_not_persisted")
        if is_bound:
            record["source_failure_evidence"] = expected_binding
        elif not is_review:
            record.pop("source_failure_evidence", None)
        _atomic_write(local_state_path, local_after)

        durable_after = _read(durable_state_path)
        durable_recovery = durable_after.get("recovery_ai")
        if (not isinstance(durable_recovery, dict) or durable_recovery.get("schema_version") != 1
                or not isinstance(durable_recovery.get("tasks"), dict)):
            raise ThreeWorkerHoldError("durable_recovery_ai_changed")
        previous = durable_recovery["tasks"].get(task_id)
        if isinstance(previous, dict) and previous.get("held") is True:
            if previous.get("source_failure_evidence") not in (None, record.get("source_failure_evidence")):
                raise ThreeWorkerHoldError("existing_durable_hold_binding_conflict")
        durable_recovery["tasks"][task_id] = dict(record)
        durable_recovery["state_updated_at"] = local_after.get("state_updated_at")
        durable_after["recovery_ai"] = durable_recovery
        _atomic_write(durable_state_path, durable_after)

        readback = _read(durable_state_path)
        _validate_fresh_state_timestamp(readback["recovery_ai"].get("state_updated_at"))
        stored = readback["recovery_ai"]["tasks"].get(task_id)
        if stored != record or stored.get("held") is not True or stored.get("source_failure_evidence") != record.get("source_failure_evidence"):
            raise ThreeWorkerHoldError("durable_recovery_hold_readback_mismatch")
        persisted.append(task_id)
    return persisted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-results", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--bindings", type=Path, required=True)
    parser.add_argument("--local-state", type=Path, required=True)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-run-sha", required=True)
    args = parser.parse_args()
    tasks = persist_three_worker_failure_holds(
        runtime_results_path=args.runtime_results, queue_path=args.queue,
        bindings_path=args.bindings, local_state_path=args.local_state,
        durable_state_path=args.durable_state, repository=args.repository,
        source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
        source_run_sha=args.source_run_sha,
    )
    print("THREE_WORKER_RECOVERY_HOLD_PERSISTED=" + ",".join(tasks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
