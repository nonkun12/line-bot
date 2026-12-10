"""Strict, read-only binding of REA handoff evidence to a live Orca lease."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

_SHA = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def validate_orca_lease_binding(
    candidate_row: object,
    queue_state: object,
    *,
    now: datetime | None = None,
) -> dict[str, str]:
    """Return the exact lease identity only when candidate and durable state agree."""
    if not isinstance(candidate_row, dict) or not isinstance(queue_state, dict):
        raise ValueError("orca_lease_binding_shape_invalid")
    task_id = candidate_row.get("task_id")
    base_sha = candidate_row.get("base_sha")
    produced_sha = candidate_row.get("produced_sha")
    source_run_id = candidate_row.get("source_run_id")
    source_run_attempt = candidate_row.get("source_run_attempt")
    lease_claim = candidate_row.get("orca_lease")
    active = queue_state.get("active_lease")
    tasks = queue_state.get("tasks")
    if (
        not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id)
        or not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha)
        or not isinstance(produced_sha, str) or not _SHA.fullmatch(produced_sha)
        or type(source_run_id) is not int or source_run_id <= 0
        or type(source_run_attempt) is not int or source_run_attempt <= 0
        or not isinstance(lease_claim, dict)
        or not isinstance(active, dict)
        or not isinstance(tasks, list)
        or queue_state.get("global_hold") is not False
        or queue_state.get("emergency_stop") is not False
    ):
        raise ValueError("orca_lease_binding_fields_invalid")
    lease_id = lease_claim.get("lease_id")
    owner = lease_claim.get("owner")
    run_id = lease_claim.get("run_id")
    expires_at = lease_claim.get("expires_at")
    if (
        not isinstance(lease_id, str) or not _HEX64.fullmatch(lease_id)
        or not isinstance(owner, str) or not owner
        or not isinstance(run_id, str) or run_id != str(source_run_id)
        or not isinstance(expires_at, str) or not expires_at
        or lease_claim.get("source_run_attempt") != source_run_attempt
        or any(active.get(key) != value for key, value in (
            ("task_id", task_id), ("owner", owner), ("run_id", run_id),
            ("lease_id", lease_id), ("expires_at", expires_at),
        ))
    ):
        raise ValueError("orca_lease_identity_mismatch")
    matching = [task for task in tasks if isinstance(task, dict) and task.get("task_id") == task_id]
    if (
        len(matching) != 1
        or matching[0].get("status") != "claimed"
        or matching[0].get("base_sha") != base_sha
    ):
        raise ValueError("orca_lease_task_state_mismatch")
    try:
        expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        current = now or datetime.now(timezone.utc)
        if expiry.tzinfo is None or current.tzinfo is None or expiry <= current:
            raise ValueError("orca_lease_expired")
    except (TypeError, ValueError, OverflowError):
        raise ValueError("orca_lease_expiry_invalid") from None
    return {
        "task_id": task_id,
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "lease_id": lease_id,
        "lease_owner": owner,
        "lease_run_id": run_id,
        "lease_expires_at": expires_at,
    }
