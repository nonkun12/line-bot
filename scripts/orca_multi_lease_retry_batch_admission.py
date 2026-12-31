"""Atomic all-three signed Recovery retry admission.

This module consumes exactly three independently signed, task-scoped retry
approvals in one durable queue CAS. It does not dispatch workers, clear HOLD,
apply patches, resume work, or authorize merge/deploy.
"""
from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from scripts.orca_multi_lease_queue import validate_state
from scripts.orca_signed_retry_admission import (
    SignedRetryAdmissionError,
    consume_signed_retry_admission,
)


class AtomicRetryBatchAdmissionError(RuntimeError):
    """The exact three-worker retry batch could not be safely consumed."""


_SHARED_BINDINGS = (
    "source_repository", "source_workflow", "source_run_id",
    "source_run_attempt", "source_sha", "artifact_sha256",
    "queue_revision", "recovery_evidence_sha256",
)


def consume_retry_batch_atomically(
    store: Any,
    admissions: list[dict[str, Any]],
    expected_bindings: list[dict[str, Any]],
    public_keys: dict[str, str],
    *,
    expected_task_ids: list[str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify three signatures and persist all replay records in one CAS.

    All approvals must refer to the same failed source run, artifact, queue
    revision, and Recovery evidence. Task and lease identities must be unique
    and match the exact caller-supplied three-task set. Any mismatch or CAS
    conflict leaves the durable queue unchanged and must result in HOLD.
    """
    try:
        if (not isinstance(admissions, list) or len(admissions) != 3
                or not isinstance(expected_bindings, list) or len(expected_bindings) != 3
                or not isinstance(expected_task_ids, list) or len(expected_task_ids) != 3
                or any(not isinstance(x, str) or not x for x in expected_task_ids)
                or len(set(expected_task_ids)) != 3):
            raise AtomicRetryBatchAdmissionError("retry_batch_requires_exact_three")

        bindings_by_task = {}
        for binding in expected_bindings:
            if not isinstance(binding, dict):
                raise AtomicRetryBatchAdmissionError("retry_batch_binding_invalid")
            task_id = binding.get("task_id")
            if task_id in bindings_by_task:
                raise AtomicRetryBatchAdmissionError("retry_batch_task_duplicate")
            bindings_by_task[task_id] = binding
        if set(bindings_by_task) != set(expected_task_ids):
            raise AtomicRetryBatchAdmissionError("retry_batch_task_set_mismatch")

        first = bindings_by_task[expected_task_ids[0]]
        for field in _SHARED_BINDINGS:
            if field not in first:
                raise AtomicRetryBatchAdmissionError("retry_batch_shared_binding_missing")
        for binding in bindings_by_task.values():
            if any(binding.get(field) != first.get(field) for field in _SHARED_BINDINGS):
                raise AtomicRetryBatchAdmissionError("retry_batch_source_binding_mismatch")

        admissions_by_task = {}
        for admission in admissions:
            if not isinstance(admission, dict):
                raise AtomicRetryBatchAdmissionError("retry_batch_approval_invalid")
            task_id = admission.get("task_id")
            if task_id in admissions_by_task:
                raise AtomicRetryBatchAdmissionError("retry_batch_approval_duplicate")
            admissions_by_task[task_id] = admission
        if set(admissions_by_task) != set(expected_task_ids):
            raise AtomicRetryBatchAdmissionError("retry_batch_approval_task_set_mismatch")

        ref_sha, state = store.load()
        validate_state(state)
        if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
            raise AtomicRetryBatchAdmissionError("retry_batch_safety_hold_active")
        if state.get("revision") != first["queue_revision"]:
            raise AtomicRetryBatchAdmissionError("retry_batch_queue_revision_mismatch")

        ledger = state.get("retry_admission_ledger")
        if ledger is None:
            ledger = {
                "schema_version": 1,
                "revision": 0,
                "consumed_approval_ids": [],
                "consumed_nonces": [],
            }

        candidate = copy.deepcopy(state)
        consumed_ids = []
        lease_ids = set()
        for task_id in expected_task_ids:
            binding = bindings_by_task[task_id]
            admission = admissions_by_task[task_id]
            lease_id = binding.get("lease_id")
            if not isinstance(lease_id, str) or lease_id in lease_ids:
                raise AtomicRetryBatchAdmissionError("retry_batch_lease_duplicate_or_invalid")
            lease_ids.add(lease_id)

            tasks = [row for row in candidate.get("tasks", [])
                     if isinstance(row, dict) and row.get("task_id") == task_id]
            receipts = [row for row in candidate.get("results", [])
                        if isinstance(row, dict) and row.get("lease_id") == lease_id]
            if len(tasks) != 1 or len(receipts) != 1:
                raise AtomicRetryBatchAdmissionError("retry_batch_task_or_receipt_ambiguous")
            task, receipt = tasks[0], receipts[0]
            if (
                task.get("status") != "failed"
                or task.get("active_lease_id") is not None
                or receipt.get("status") != "failed"
                or receipt.get("task_id") != task_id
                or receipt.get("base_sha") != binding.get("source_sha")
                or receipt.get("source_run_id") != binding.get("source_run_id")
                or receipt.get("source_run_attempt") != binding.get("source_run_attempt")
                or receipt.get("source_repository") != binding.get("source_repository")
                or receipt.get("source_workflow") != binding.get("source_workflow")
                or lease_id in candidate.get("leases", {})
                or type(task.get("attempts")) is not int
                or type(task.get("max_attempts")) is not int
                or task["attempts"] >= task["max_attempts"]
                or task.get("base_sha") != binding.get("source_sha")
            ):
                raise AtomicRetryBatchAdmissionError("retry_batch_failure_provenance_mismatch")

            ledger = consume_signed_retry_admission(
                ledger, admission, binding, public_keys, now=now
            )
            consumed_ids.append(admission["approval_id"])

        candidate["retry_admission_ledger"] = ledger
        candidate["revision"] += 1
        validate_state(candidate)
        commit_sha = store.commit(expected_ref_sha=ref_sha, new_state=candidate)
        if not isinstance(commit_sha, str) or len(commit_sha) != 40:
            raise AtomicRetryBatchAdmissionError("retry_batch_commit_unconfirmed")
        return {
            "status": "BATCH_CONSUMED_FOR_REVIEW",
            "task_ids": list(expected_task_ids),
            "approval_ids": consumed_ids,
            "queue_revision": candidate["revision"],
            "commit_sha": commit_sha,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "repair_executed": False,
            "hold_clear_authorized": False,
            "resume_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }
    except AtomicRetryBatchAdmissionError:
        raise
    except SignedRetryAdmissionError as exc:
        raise AtomicRetryBatchAdmissionError(str(exc)) from None
    except Exception as exc:
        raise AtomicRetryBatchAdmissionError(
            "retry_batch_atomic_consume_failed:" + type(exc).__name__
        ) from None
