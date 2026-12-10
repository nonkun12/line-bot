"""Small transactional adapter connecting Orca transitions to durable GitHub state."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from scripts.orca_queue_engine import (
    claim as transition_claim,
    complete as transition_complete,
    enqueue as transition_enqueue,
    expire_lease as transition_expire_lease,
    fail as transition_fail,
)


class OrcaQueueRuntime:
    """One-read/one-transition/one-CAS-write runtime; conflicts are never retried."""

    def __init__(self, *, store, approval_verifier: Callable[[dict, dict], bool]):
        if not callable(approval_verifier):
            raise ValueError("approval_verifier_required")
        self.store = store
        self.approval_verifier = approval_verifier

    def admit(self, task: dict, approval: dict, *, now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_enqueue(
            state, task, approval,
            approval_verifier=self.approval_verifier, now=now,
        )
        return self.store.commit(expected_ref_sha=ref, new_state=changed)

    def claim(self, *, owner: str, run_id: str, lease_seconds: int = 300,
              now: datetime | None = None) -> tuple[str, dict]:
        ref, state = self.store.load()
        changed, task = transition_claim(
            state, owner=owner, run_id=run_id,
            lease_seconds=lease_seconds,
            approval_verifier=self.approval_verifier,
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
