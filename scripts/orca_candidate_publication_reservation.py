"""Atomic, fail-closed reservation of a complete three-worker publication batch.

Call this pure transition only after signature preflight. Persist its returned
state through GitHubMultiLeaseStateStore.commit(expected_ref_sha=..., ...).
No Git ref is written here; callers must not publish candidate branches unless
the CAS commit succeeds and the reservation receipt is reloaded and confirmed.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from scripts.orca_multi_lease_queue import validate_state


class CandidatePublicationReservationError(ValueError):
    """The complete publication batch cannot be reserved atomically."""


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def reserve_three_worker_candidate_publication(
    state: dict[str, Any],
    *,
    candidate_plan: dict[str, Any],
    preflight: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return one revision-incremented state reserving all three IDs or none."""
    if not isinstance(state, dict) or not isinstance(candidate_plan, dict) or not isinstance(preflight, dict):
        raise CandidatePublicationReservationError("reservation_input_invalid")
    try:
        validate_state(state)
    except Exception:
        raise CandidatePublicationReservationError("reservation_state_invalid") from None
    if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
        raise CandidatePublicationReservationError("safety_stop_active")
    revision = state.get("revision")
    if type(revision) is not int or revision < 0:
        raise CandidatePublicationReservationError("state_revision_invalid")
    if preflight.get("status") != "THREE_WORKER_PUBLICATION_PREFLIGHT_VERIFIED_PENDING_ATOMIC_RESERVATION":
        raise CandidatePublicationReservationError("signature_preflight_required")
    if preflight.get("candidate_publication_preflight_verified") is not True:
        raise CandidatePublicationReservationError("signature_preflight_not_verified")
    if any(preflight.get(flag) is not False for flag in (
        "candidate_publication_authorized", "execution_authorized",
        "patch_authorized", "merge_deploy_authorized",
    )):
        raise CandidatePublicationReservationError("unexpected_authority_flag")

    candidates = candidate_plan.get("candidates")
    verified = preflight.get("candidates")
    approval_ids = preflight.get("approval_ids_to_reserve")
    source_run_id = candidate_plan.get("source_run_id")
    if (
        candidate_plan.get("status") != "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION"
        or type(source_run_id) is not int or source_run_id <= 0
        or preflight.get("source_run_id") != source_run_id
        or not isinstance(candidates, list) or len(candidates) != 3
        or not isinstance(verified, list) or len(verified) != 3
        or not isinstance(approval_ids, list) or len(approval_ids) != 3
        or any(not isinstance(item, str) or not item.strip() for item in approval_ids)
        or len(set(approval_ids)) != 3 or approval_ids != sorted(approval_ids)
    ):
        raise CandidatePublicationReservationError("exact_three_candidate_batch_required")

    candidate_by_task = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise CandidatePublicationReservationError("candidate_row_invalid")
        task_id = candidate.get("task_id")
        if not isinstance(task_id, str) or not task_id or task_id in candidate_by_task:
            raise CandidatePublicationReservationError("candidate_task_identity_invalid")
        candidate_by_task[task_id] = candidate
    verified_by_task = {}
    for row in verified:
        if not isinstance(row, dict):
            raise CandidatePublicationReservationError("verified_row_invalid")
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or task_id in verified_by_task:
            raise CandidatePublicationReservationError("verified_task_identity_invalid")
        verified_by_task[task_id] = row
    if set(candidate_by_task) != set(verified_by_task):
        raise CandidatePublicationReservationError("verified_candidate_set_mismatch")

    for task_id, candidate in candidate_by_task.items():
        row = verified_by_task[task_id]
        if (
            row.get("candidate_publication_preflight_verified") is not True
            or row.get("candidate_publication_authorized") is not False
            or row.get("execution_authorized") is not False
            or row.get("patch_authorized") is not False
            or row.get("merge_deploy_authorized") is not False
            or any(row.get(field) != candidate.get(field) for field in (
                "candidate_branch", "lease_id", "patch_sha256",
            ))
        ):
            raise CandidatePublicationReservationError("verified_candidate_binding_mismatch")

    consumed = state.get("consumed_candidate_publication_approval_ids", [])
    reservations = state.get("candidate_publication_reservations", {})
    if (
        not isinstance(consumed, list) or any(not isinstance(x, str) for x in consumed)
        or len(consumed) != len(set(consumed))
        or not isinstance(reservations, dict)
    ):
        raise CandidatePublicationReservationError("reservation_state_invalid")
    if set(approval_ids) & set(consumed):
        raise CandidatePublicationReservationError("approval_replay_rejected")

    # Require every candidate lease to still be active and bound to the exact task.
    leases = state.get("leases")
    tasks = state.get("tasks")
    if not isinstance(leases, dict) or not isinstance(tasks, list):
        raise CandidatePublicationReservationError("lease_state_missing")
    tasks_by_id = {task.get("task_id"): task for task in tasks if isinstance(task, dict)}
    if len(tasks_by_id) != len(tasks):
        raise CandidatePublicationReservationError("task_state_invalid")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise CandidatePublicationReservationError("reservation_clock_timezone_required")
    current = current.astimezone(timezone.utc)
    for task_id, candidate in candidate_by_task.items():
        lease_id = candidate.get("lease_id")
        task = tasks_by_id.get(task_id)
        lease = leases.get(lease_id) if isinstance(lease_id, str) else None
        if (
            not isinstance(task, dict) or task.get("status") != "leased"
            or task.get("active_lease_id") != lease_id
            or not isinstance(lease, dict) or lease.get("task_id") != task_id
            or lease.get("base_sha") != candidate.get("base_sha")
            or datetime.fromisoformat(lease["expires_at"].replace("Z", "+00:00")).astimezone(timezone.utc) <= current
        ):
            raise CandidatePublicationReservationError("candidate_lease_not_active")

    batch_binding = {
        "source_run_id": source_run_id,
        "candidates": sorted(candidates, key=lambda row: row["task_id"]),
        "approval_ids": approval_ids,
    }
    batch_digest = _canonical_digest(batch_binding)
    existing = reservations.get(batch_digest)
    if existing is not None:
        # Idempotent replay is read-only; callers must not issue another write.
        if existing.get("approval_ids") == approval_ids and existing.get("status") == "reserved":
            raise CandidatePublicationReservationError("batch_already_reserved")
        raise CandidatePublicationReservationError("reservation_digest_collision")

    result = copy.deepcopy(state)
    result["consumed_candidate_publication_approval_ids"] = sorted(consumed + approval_ids)
    result["candidate_publication_reservations"] = copy.deepcopy(reservations)
    result["candidate_publication_reservations"][batch_digest] = {
        "batch_digest": batch_digest,
        "source_run_id": source_run_id,
        "task_ids": sorted(candidate_by_task),
        "approval_ids": approval_ids,
        "status": "reserved",
        "reserved_at": current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    result["revision"] = revision + 1
    # Reservation itself grants no publication, execution, patch, merge or deploy authority.
    return result


def reserve_three_worker_candidate_publication_durably(
    store: Any,
    *,
    candidate_plan: dict[str, Any],
    preflight: dict[str, Any],
    max_cas_attempts: int = 3,
) -> dict[str, Any]:
    """CAS-persist the complete reservation, then reload to confirm it.

    The store must expose load() -> (ref_sha, state) and commit(...). No branch
    publication is performed. A failed/ambiguous write is never treated as
    authorization unless a fresh read confirms the complete reservation.
    """
    if type(max_cas_attempts) is not int or not 1 <= max_cas_attempts <= 5:
        raise CandidatePublicationReservationError("cas_attempt_limit_invalid")
    approval_ids = preflight.get("approval_ids_to_reserve") if isinstance(preflight, dict) else None
    candidates = candidate_plan.get("candidates") if isinstance(candidate_plan, dict) else None
    source_run_id = candidate_plan.get("source_run_id") if isinstance(candidate_plan, dict) else None
    if not isinstance(approval_ids, list) or not isinstance(candidates, list):
        raise CandidatePublicationReservationError("reservation_input_invalid")
    batch_digest = _canonical_digest({
        "source_run_id": source_run_id,
        "candidates": sorted(candidates, key=lambda row: row["task_id"]),
        "approval_ids": approval_ids,
    })

    last_conflict = False
    for _ in range(max_cas_attempts):
        ref_sha, state = store.load()
        existing = state.get("candidate_publication_reservations", {}).get(batch_digest)
        if existing is not None:
            consumed = state.get("consumed_candidate_publication_approval_ids", [])
            if (
                existing.get("status") == "reserved"
                and existing.get("approval_ids") == approval_ids
                and set(approval_ids).issubset(set(consumed))
            ):
                return {
                    "status": "THREE_WORKER_APPROVALS_RESERVED",
                    "batch_digest": batch_digest,
                    "approval_ids": approval_ids,
                    "revision": state["revision"],
                    "ref_sha": ref_sha,
                    "idempotent": True,
                    "candidate_publication_authorized": False,
                    "execution_authorized": False,
                    "patch_authorized": False,
                    "merge_deploy_authorized": False,
                }
            raise CandidatePublicationReservationError("reservation_record_inconsistent")
        updated = reserve_three_worker_candidate_publication(
            state, candidate_plan=candidate_plan, preflight=preflight,
        )
        try:
            committed_ref = store.commit(expected_ref_sha=ref_sha, new_state=updated)
        except Exception as exc:
            # Only a proven ref conflict may be retried. For any ambiguous write,
            # read back once and accept only an exact complete reservation.
            if type(exc).__name__ == "MultiLeaseStateConflict":
                last_conflict = True
                continue
            try:
                confirmed_ref, confirmed = store.load()
                record = confirmed.get("candidate_publication_reservations", {}).get(batch_digest)
                consumed = confirmed.get("consumed_candidate_publication_approval_ids", [])
                if not (
                    isinstance(record, dict) and record.get("status") == "reserved"
                    and record.get("approval_ids") == approval_ids
                    and set(approval_ids).issubset(set(consumed))
                ):
                    raise CandidatePublicationReservationError("reservation_write_unconfirmed") from None
                return {
                    "status": "THREE_WORKER_APPROVALS_RESERVED",
                    "batch_digest": batch_digest,
                    "approval_ids": approval_ids,
                    "revision": confirmed["revision"],
                    "ref_sha": confirmed_ref,
                    "idempotent": True,
                    "candidate_publication_authorized": False,
                    "execution_authorized": False,
                    "patch_authorized": False,
                    "merge_deploy_authorized": False,
                }
            except CandidatePublicationReservationError:
                raise
            except Exception:
                raise CandidatePublicationReservationError("reservation_write_unconfirmed") from None

        confirmed_ref, confirmed = store.load()
        record = confirmed.get("candidate_publication_reservations", {}).get(batch_digest)
        consumed = confirmed.get("consumed_candidate_publication_approval_ids", [])
        if (
            not isinstance(record, dict) or record.get("status") != "reserved"
            or record.get("approval_ids") != approval_ids
            or not set(approval_ids).issubset(set(consumed))
            or confirmed.get("revision") != updated["revision"]
            or confirmed_ref != committed_ref
        ):
            raise CandidatePublicationReservationError("reservation_readback_mismatch")
        return {
            "status": "THREE_WORKER_APPROVALS_RESERVED",
            "batch_digest": batch_digest,
            "approval_ids": approval_ids,
            "revision": confirmed["revision"],
            "ref_sha": confirmed_ref,
            "idempotent": False,
            "candidate_publication_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }

    if last_conflict:
        raise CandidatePublicationReservationError("reservation_cas_conflict_exhausted")
    raise CandidatePublicationReservationError("reservation_not_committed")


def verify_and_reserve_three_worker_candidate_publication(
    store: Any,
    *,
    candidate_plan: dict[str, Any],
    approvals_by_task: dict[str, dict[str, Any]],
    repository_full_name: str,
    source_event: str,
    public_keys: dict[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify all Ed25519 approvals, then reserve all three IDs through CAS.

    This is the only supported orchestration entrypoint in this module. It
    deliberately stops after durable reservation; it does not create candidate
    refs, dispatch REA, apply patches, merge, deploy, or clear safety holds.
    """
    from scripts.orca_candidate_publication_approval import (
        verify_three_worker_candidate_publication_batch,
    )

    try:
        _ref_sha, snapshot = store.load()
    except Exception:
        raise CandidatePublicationReservationError("reservation_state_unavailable") from None
    consumed = snapshot.get("consumed_candidate_publication_approval_ids", [])
    if not isinstance(consumed, list):
        raise CandidatePublicationReservationError("reservation_state_invalid")
    try:
        preflight = verify_three_worker_candidate_publication_batch(
            candidate_plan,
            approvals_by_task,
            repository_full_name=repository_full_name,
            source_event=source_event,
            public_keys=public_keys,
            consumed_approval_ids=consumed,
            now=now,
        )
    except Exception:
        raise CandidatePublicationReservationError("three_worker_signature_preflight_rejected") from None
    return reserve_three_worker_candidate_publication_durably(
        store,
        candidate_plan=candidate_plan,
        preflight=preflight,
    )
