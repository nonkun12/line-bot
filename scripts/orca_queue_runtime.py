"""Small transactional adapter connecting Orca transitions to durable GitHub state."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from scripts.orca_queue_engine import (
    QueueTransitionError,
    claim as transition_claim,
    complete_review_pending as transition_complete_review_pending,
    complete as transition_complete,
    enqueue as transition_enqueue,
    expire_lease as transition_expire_lease,
    fail as transition_fail,
    mark_review_pending as transition_mark_review_pending,
)


class OrcaQueueRuntime:
    """CAS-backed queue runtime; expired-lease recovery may commit before claim.

    Each state transition is persisted independently and conflicts are never retried.
    A claim that first recovers an expired lease can therefore perform two CAS writes:
    one for durable recovery, then one for the new claim.
    """

    def __init__(self, *, store, approval_verifier: Callable[[dict, dict], bool],\n                 completion_attestation_verifier: Callable[[dict, dict], bool] | None = None):
        if not callable(approval_verifier):
            raise ValueError("approval_verifier_required")
        self.store = store
        self.approval_verifier = approval_verifier
        self.completion_attestation_verifier = completion_attestation_verifier

    def admit(self, task: dict, approval: dict, *, now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_enqueue(
            state, task, approval,
            approval_verifier=self.approval_verifier, now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def claim(self, *, owner: str, run_id: str, lease_seconds: int = 2700,
              task_validator: Callable[[dict], bool] | None = None,
              now: datetime | None = None) -> tuple[str, dict]:
        ref, state = self.store.load()
        # Persist expiry recovery even when no queued task remains. Otherwise a
        # queue_empty exception would discard the recovery transition and leave
        # the stale lease permanently active.
        if state.get("active_lease") is not None:
            try:
                recovered = transition_expire_lease(state, now=now)
            except QueueTransitionError as exc:
                if str(exc) != "lease_not_expired":
                    raise
            else:
                self.store.commit(expected_ref_sha=ref, new_state=recovered)
                ref, state = self.store.load()
        changed, task = transition_claim(
            state, owner=owner, run_id=run_id,
            lease_seconds=lease_seconds,
            approval_verifier=self.approval_verifier,
            task_validator=task_validator,
            now=now,
        )
        commit_sha = self.store.commit(expected_ref_sha=ref, new_state=changed)
        return commit_sha, task

    def complete(self, *, task_id: str, owner: str, run_id: str,
                 now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_complete(
            state, task_id=task_id, owner=owner, run_id=run_id, now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def mark_review_pending(
        self, *, task_id: str, owner: str, run_id: str,
        evidence: dict, now: datetime | None = None,
    ) -> str:
        """Persist verified-but-not-approved evidence and release its exact lease."""
        ref, state = self.store.load()
        changed = transition_mark_review_pending(
            state, task_id=task_id, owner=owner, run_id=run_id,
            evidence=evidence, now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def complete_review_pending(
        self, *, task_id: str, attestation: dict, now: datetime | None = None,
    ) -> str:
        """Complete a review-pending task only with a trusted injected attestation verifier.

        The queue state and its consumed completion nonce are persisted together
        in one CAS commit. No separate replay-marker write is performed.
        """
        if not callable(self.completion_attestation_verifier):
            raise QueueTransitionError("completion_attestation_verifier_required")
        ref, state = self.store.load()
        changed = transition_complete_review_pending(
            state, task_id=task_id, attestation=attestation,
            completion_attestation_verifier=self.completion_attestation_verifier,
            now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def fail(self, *, task_id: str, owner: str, run_id: str, retryable: bool,
             now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_fail(
            state, task_id=task_id, owner=owner, run_id=run_id,
            retryable=retryable, now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def expire_lease(self, *, now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_expire_lease(state, now=now)
        return self.store.commit(expected_ref_sha=ref, new_state=changed)
