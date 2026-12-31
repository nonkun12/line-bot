"""Prepare an atomic all-three signed Recovery retry-admission queue update.

The returned state must be persisted by the caller with the queue's existing
GitHub ref/SHA compare-and-swap. This pure function performs no dispatch,
repair, patch, resume, HOLD clearing, merge, or deploy.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from scripts.orca_multi_lease_queue import validate_state
from scripts.orca_signed_retry_admission import (
    BINDINGS,
    SignedRetryAdmissionError,
    consume_signed_retry_admission,
)


class AtomicRetryBatchAdmissionError(RuntimeError):
    """The exact three-worker retry batch could not be safely prepared."""


_SHARED_BINDINGS = tuple(
    field for field in BINDINGS
    if field not in {"task_id", "lease_id"}
)


def prepare_retry_batch_consumption(
    state: dict[str, Any],
    admissions: list[dict[str, Any]],
    expected_bindings: list[dict[str, Any]],
    public_keys: dict[str, str],
    *,
    expected_task_ids: list[str],
    now: datetime | None = None,
    create_child_tasks: bool = False,
    private_key=None,
    key_id: str | None = None,
    recovery_evidence_sha256: str | None = None,
) -> dict[str, Any]:
    """Return one validated queue-state transition consuming all three approvals.

    Every signature is checked against exact source-run, source-SHA, artifact,
    queue-revision, Recovery-evidence, task, and lease bindings. No mutation is
    returned unless all three approvals and failure receipts validate.
    Persist the returned state with one queue ref/SHA CAS.
    """
    try:
        if (
            not isinstance(admissions, list) or len(admissions) != 3
            or not isinstance(expected_bindings, list) or len(expected_bindings) != 3
            or not isinstance(expected_task_ids, list) or len(expected_task_ids) != 3
            or any(not isinstance(x, str) or not x for x in expected_task_ids)
            or len(set(expected_task_ids)) != 3
        ):
            raise AtomicRetryBatchAdmissionError("retry_batch_requires_exact_three")

        validate_state(state)
        if state["global_hold"] or state["emergency_stop"]:
            raise AtomicRetryBatchAdmissionError("retry_batch_safety_hold_active")

        bindings_by_task = {}
        for binding in expected_bindings:
            if not isinstance(binding, dict) or set(binding) != set(BINDINGS):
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
        if state["revision"] != first["queue_revision"]:
            raise AtomicRetryBatchAdmissionError("retry_batch_queue_revision_mismatch")

        approvals_by_task = {}
        for approval in admissions:
            if not isinstance(approval, dict):
                raise AtomicRetryBatchAdmissionError("retry_batch_approval_invalid")
            task_id = approval.get("task_id")
            if task_id in approvals_by_task:
                raise AtomicRetryBatchAdmissionError("retry_batch_approval_duplicate")
            approvals_by_task[task_id] = approval
        if set(approvals_by_task) != set(expected_task_ids):
            raise AtomicRetryBatchAdmissionError("retry_batch_approval_task_set_mismatch")

        consumed = state.get("consumed_retry_approvals", [])
        ledger = {
            "schema_version": 1,
            "revision": len(consumed),
            "consumed_approval_ids": [row["approval_id"] for row in consumed],
            "consumed_nonces": [row["nonce"] for row in consumed],
        }
        candidate = copy.deepcopy(state)
        now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        consumed_rows = []

        for task_id in expected_task_ids:
            binding = bindings_by_task[task_id]
            approval = approvals_by_task[task_id]
            lease_id = binding["lease_id"]
            task_rows = [row for row in candidate["tasks"] if row["task_id"] == task_id]
            receipt_rows = [row for row in candidate["results"] if row.get("lease_id") == lease_id]
            latest = next((row for row in reversed(candidate["results"])
                           if row.get("task_id") == task_id), None)
            if len(task_rows) != 1 or len(receipt_rows) != 1:
                raise AtomicRetryBatchAdmissionError("retry_batch_task_or_receipt_ambiguous")
            task, receipt = task_rows[0], receipt_rows[0]
            if (
                approval.get("task_id") != task_id
                or task.get("status") != "failed"
                or task.get("active_lease_id") is not None
                or task.get("base_sha") != binding["source_sha"]
                or type(task.get("attempts")) is not int
                or type(task.get("max_attempts")) is not int
                or (not create_child_tasks and task["attempts"] >= task["max_attempts"])
                or receipt is not latest
                or receipt.get("status") != "failed"
                or receipt.get("task_id") != task_id
                or receipt.get("base_sha") != binding["source_sha"]
                or receipt.get("source_run_id") != binding["source_run_id"]
                or receipt.get("source_run_attempt") != binding["source_run_attempt"]
                or receipt.get("source_repository") != binding["source_repository"]
                or receipt.get("source_workflow") != binding["source_workflow"]
                or lease_id in candidate["leases"]
            ):
                raise AtomicRetryBatchAdmissionError("retry_batch_failure_provenance_mismatch")

            ledger = consume_signed_retry_admission(
                ledger, approval, binding, public_keys, now=now
            )
            if create_child_tasks:
                from scripts.orca_child_task_approval import make_child_task
                if (private_key is None or not isinstance(key_id, str) or not key_id
                        or not isinstance(recovery_evidence_sha256, str)
                        or len(recovery_evidence_sha256) != 64):
                    raise AtomicRetryBatchAdmissionError("child_retry_signing_context_missing")
                child = make_child_task(
                    task, parent_lease_id=lease_id,
                    failed_receipt_sha256=receipt["evidence_sha256"],
                    recovery_evidence_sha256=recovery_evidence_sha256,
                    queue_revision=state["revision"], private_key=private_key,
                    key_id=key_id, now=now_utc,
                )
                if any(row.get("task_id") == child["task_id"] for row in candidate["tasks"]):
                    raise AtomicRetryBatchAdmissionError("child_task_id_collision")
                candidate["tasks"].append(child)
                consumed_rows.append({
                    "approval_id": approval["approval_id"],
                    "nonce": approval["nonce"],
                    "task_id": task_id,
                    "child_task_id": child["task_id"],
                    "failed_receipt_sha256": receipt["evidence_sha256"],
                    "proposed_retry_attempt": 1,
                    "consumed_at": now_utc.isoformat().replace("+00:00", "Z"),
                })
            else:
                task["status"] = "review_pending"
                task["updated_at"] = now_utc.isoformat().replace("+00:00", "Z")
                consumed_rows.append({
                    "approval_id": approval["approval_id"],
                    "nonce": approval["nonce"],
                    "task_id": task_id,
                    "failed_receipt_sha256": receipt["evidence_sha256"],
                    "proposed_retry_attempt": task["attempts"] + 1,
                    "consumed_at": now_utc.isoformat().replace("+00:00", "Z"),
                })

        candidate["consumed_retry_approvals"].extend(consumed_rows)
        candidate["revision"] = state["revision"] + 1
        validate_state(candidate)
        return candidate
    except AtomicRetryBatchAdmissionError:
        raise
    except SignedRetryAdmissionError as exc:
        raise AtomicRetryBatchAdmissionError(str(exc)) from None
    except Exception as exc:
        raise AtomicRetryBatchAdmissionError(
            "retry_batch_validation_failed:" + type(exc).__name__
        ) from None
