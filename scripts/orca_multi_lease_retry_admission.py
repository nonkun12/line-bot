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
        lease = state.get("leases", {}).get(lease_id)
        if not isinstance(lease, dict) or lease.get("task_id") != task_id:
            raise AtomicRetryAdmissionError("retry_lease_binding_mismatch")
        if (
            lease.get("source_run_id") != expected_bindings.get("source_run_id")
            or lease.get("source_run_attempt") != expected_bindings.get("source_run_attempt")
            or lease.get("base_sha") != expected_bindings.get("source_sha")
        ):
            raise AtomicRetryAdmissionError("retry_source_provenance_mismatch")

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
