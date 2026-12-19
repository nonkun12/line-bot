"""Supervisor-side projection of durable Recovery AI state into task-bound evidence.

This adapter never clears HOLD or manufactures a success. ALLOW_COMPLETION is
emitted only when RecoveryStore has a verified success record for the exact
task/base SHA/produced SHA/nonce and the task has no active hold or review gate.
Lease/logical-task identity must be supplied by the trusted supervisor.
"""
from __future__ import annotations

import re
from typing import Any

from scripts.recovery_ai import RecoveryStateError, RecoveryStore


_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")


def build_recovery_decision_evidence(
    store: RecoveryStore,
    *,
    task_id: str,
    logical_task_id: str,
    lease_id: str,
    owner: str,
    run_nonce: str,
    source_sha: str,
) -> dict[str, Any]:
    """Build immutable identity-bound evidence from the durable RecoveryStore."""
    for name, value in {
        "task_id": task_id,
        "logical_task_id": logical_task_id,
        "lease_id": lease_id,
        "owner": owner,
    }.items():
        if not isinstance(value, str) or not value.strip():
            raise RecoveryStateError("recovery_supervisor_identity_invalid:" + name)
    if not isinstance(run_nonce, str) or not _NONCE.fullmatch(run_nonce):
        raise RecoveryStateError("recovery_supervisor_nonce_invalid")
    if not isinstance(source_sha, str) or not _SHA40.fullmatch(source_sha):
        raise RecoveryStateError("recovery_supervisor_source_sha_invalid")

    # One atomic read prevents a global security HOLD from racing between
    # separate task/global status reads.
    snapshot = store.supervisor_task_snapshot(task_id)
    if snapshot.get("blocked") is not False:
        raise RecoveryStateError("recovery_supervisor_hold_active")
    record = snapshot["task"]
    if record.get("held") is not False:
        raise RecoveryStateError("recovery_supervisor_hold_ambiguous")
    if record.get("resume_requires_review", False) is not False:
        raise RecoveryStateError("recovery_supervisor_review_pending")

    success = record.get("last_success_evidence")
    if not isinstance(success, dict):
        raise RecoveryStateError("recovery_supervisor_verified_success_missing")
    if (
        success.get("task_id") != task_id
        or success.get("base_sha") != source_sha
        or success.get("run_nonce") != run_nonce
        or not isinstance(success.get("produced_sha"), str)
        or not _SHA40.fullmatch(success["produced_sha"])
        or not isinstance(record.get("last_success_at"), str)
        or not record["last_success_at"].strip()
    ):
        raise RecoveryStateError("recovery_supervisor_success_identity_mismatch")

    return {
        "task_id": task_id,
        "logical_task_id": logical_task_id,
        "lease_id": lease_id,
        "owner": owner,
        "run_nonce": run_nonce,
        "source_sha": source_sha,
        "decision": "ALLOW_COMPLETION",
        "status": "CLEAR",
        "held": False,
        "resume_requires_review": False,
        "success_evidence": dict(success),
        "last_success_at": record["last_success_at"],
        "recovery_state_updated_at": snapshot["state_updated_at"],
    }
