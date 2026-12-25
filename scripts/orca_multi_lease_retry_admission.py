"""Atomic one-time signed retry admission in the multi-lease queue document.

This is a persistence primitive only. It never dispatches work, clears HOLD,
applies patches, or authorizes merge/deploy. The caller must independently
verify the downloaded artifact bytes and Recovery AI evidence before invoking.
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


class AtomicRetryAdmissionError(RuntimeError):
    """Retry admission could not be durably consumed."""


def consume_retry_admission_atomically(
    store: Any,
    admission: dict[str, Any],
    expected_bindings: dict[str, Any],
    public_keys: dict[str, str],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify and consume one admission with the queue's exact Git-ref CAS.

    The signed queue_revision must equal the loaded queue revision. The source
    run identity and base SHA must also match the active lease. The replay
    ledger and queue revision are committed in the same queue JSON document,
    so a concurrent consumer cannot successfully consume the same nonce.
    """
    try:
        ref_sha, state = store.load()
        validate_state(state)
        if not isinstance(expected_bindings, dict):
            raise AtomicRetryAdmissionError("retry_bindings_invalid")
        if expected_bindings.get("queue_revision") != state.get("revision"):
            raise AtomicRetryAdmissionError("retry_queue_revision_mismatch")

        lease_id = expected_bindings.get("lease_id")
        task_id = expected_bindings.get("task_id")
        task_matches = [
            task for task in state.get("tasks", [])
            if isinstance(task, dict) and task.get("task_id") == task_id
        ]
        if len(task_matches) != 1:
            raise AtomicRetryAdmissionError("retry_task_binding_mismatch")
        task = task_matches[0]
        # A failed worker's active lease is intentionally removed by fail_lease().
        # Retry admission must bind to the immutable terminal failure receipt,
        # not require the already-released lease to remain active.
        receipts = [
            row for row in state.get("results", [])
            if isinstance(row, dict) and row.get("lease_id") == lease_id
        ]
        if len(receipts) != 1:
            raise AtomicRetryAdmissionError("retry_failure_receipt_missing_or_ambiguous")
        receipt = receipts[0]
        if (
            receipt.get("status") != "failed"
            or receipt.get("task_id") != task_id
            or receipt.get("source_run_id") != expected_bindings.get("source_run_id")
            or receipt.get("source_run_attempt") != expected_bindings.get("source_run_attempt")
            or receipt.get("source_repository") != expected_bindings.get("source_repository")
            or receipt.get("source_workflow") != expected_bindings.get("source_workflow")
            or receipt.get("base_sha") != expected_bindings.get("source_sha")
            or lease_id in state.get("leases", {})
            or task.get("active_lease_id") is not None
            or task.get("status") != "failed"
        ):
            raise AtomicRetryAdmissionError("retry_failure_provenance_mismatch")
        if (
            type(task.get("attempts")) is not int
            or type(task.get("max_attempts")) is not int
            or task["attempts"] >= task["max_attempts"]
        ):
            raise AtomicRetryAdmissionError("retry_attempts_exhausted")

        ledger = state.get("retry_admission_ledger")
        if ledger is None:
            ledger = {
                "schema_version": 1,
                "revision": 0,
                "consumed_approval_ids": [],
                "consumed_nonces": [],
            }
        consumed = consume_signed_retry_admission(
            ledger, admission, expected_bindings, public_keys, now=now
        )

        candidate = copy.deepcopy(state)
        candidate["retry_admission_ledger"] = consumed
        candidate["revision"] += 1
        validate_state(candidate)
        commit_sha = store.commit(expected_ref_sha=ref_sha, new_state=candidate)
        if not isinstance(commit_sha, str) or len(commit_sha) != 40:
            raise AtomicRetryAdmissionError("retry_admission_commit_unconfirmed")
        return {
            "status": "CONSUMED_FOR_REVIEW",
            "queue_revision": candidate["revision"],
            "commit_sha": commit_sha,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    except AtomicRetryAdmissionError:
        raise
    except SignedRetryAdmissionError as exc:
        raise AtomicRetryAdmissionError(str(exc)) from None
    except Exception as exc:
        # Do not leak tokens, request payloads, or transport details.
        raise AtomicRetryAdmissionError(
            "retry_admission_atomic_consume_failed:" + type(exc).__name__
        ) from None
