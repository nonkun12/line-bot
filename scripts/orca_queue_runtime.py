"""Small transactional adapter connecting Orca transitions to durable GitHub state."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from scripts.orca_queue_engine import (
    QueueTransitionError,
    claim as transition_claim,
    complete as transition_complete,
    enqueue as transition_enqueue,
    expire_lease as transition_expire_lease,
    fail as transition_fail,
    mark_review_pending as transition_mark_review_pending,
    quarantine as transition_quarantine,
)


class OrcaQueueRuntime:
    """CAS-backed queue runtime; expired-lease recovery may commit before claim.

    Each state transition is persisted independently and conflicts are never retried.
    A claim that first recovers an expired lease can therefore perform two CAS writes:
    one for durable recovery, then one for the new claim.
    """

    def __init__(self, *, store, approval_verifier: Callable[[dict, dict], bool],
                 completion_attestation_verifier: Callable[..., dict] | None = None,
                 completion_attestation_identity: Callable[[dict, dict, str, str], dict] | None = None):
        if not callable(approval_verifier):
            raise ValueError("approval_verifier_required")
        if completion_attestation_verifier is not None and not callable(completion_attestation_verifier):
            raise ValueError("completion_attestation_verifier_invalid")
        if completion_attestation_identity is not None and not callable(completion_attestation_identity):
            raise ValueError("completion_attestation_identity_invalid")
        self.store = store
        self.approval_verifier = approval_verifier
        self.completion_attestation_verifier = completion_attestation_verifier
        self.completion_attestation_identity = completion_attestation_identity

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
                 attestation_bytes: bytes | None = None,
                 now: datetime | None = None) -> str:
        """Complete only after an injected cryptographic verifier accepts the exact task/lease."""
        verifier = self.completion_attestation_verifier
        if not callable(verifier):
            raise RuntimeError("completion_attestation_verifier_unavailable")
        if not isinstance(attestation_bytes, bytes) or not attestation_bytes:
            raise RuntimeError("completion_attestation_bytes_missing")
        identity_factory = self.completion_attestation_identity
        if not callable(identity_factory):
            raise RuntimeError("completion_attestation_identity_factory_unavailable")
        ref, state = self.store.load()
        lease = state.get("active_lease")
        task = next((item for item in state.get("tasks", [])
                     if isinstance(item, dict) and item.get("task_id") == task_id), None)
        if not isinstance(lease, dict) or not isinstance(task, dict):
            raise RuntimeError("completion_lease_or_task_missing")
        try:
            expected_attestation_identity = identity_factory(task, lease, owner, run_id)
        except Exception:
            raise RuntimeError("completion_attestation_identity_derivation_failed") from None
        if not isinstance(expected_attestation_identity, dict):
            raise RuntimeError("completion_attestation_identity_invalid")
        expected = {
            "task_id": task_id,
            "base_sha": task.get("base_sha"),
            "lease_id": lease.get("lease_id"),
            "owner": owner,
            "run_id": int(run_id) if isinstance(run_id, str) and run_id.isdigit() else run_id,
        }
        for key, value in expected.items():
            if expected_attestation_identity.get(key) != value:
                raise RuntimeError("completion_attestation_identity_mismatch:" + key)
        try:
            verified = verifier(attestation_bytes, expected=expected_attestation_identity)
        except Exception:
            raise RuntimeError("completion_attestation_verification_failed") from None
        if not isinstance(verified, dict) or verified.get("status") != "VERIFIED":
            raise RuntimeError("completion_attestation_not_verified")
        if any(verified.get(key) != value for key, value in expected.items()):
            raise RuntimeError("completion_attestation_verified_identity_mismatch")
        envelope_digest = verified.get("envelope_sha256")
        if (not isinstance(envelope_digest, str) or len(envelope_digest) != 64
                or any(ch not in "0123456789abcdef" for ch in envelope_digest)):
            raise RuntimeError("completion_attestation_digest_invalid")
        changed = transition_complete(
            state, task_id=task_id, owner=owner, run_id=run_id,
            completion_evidence={
                "schema_version": 1,
                "status": "VERIFIED",
                "envelope_sha256": envelope_digest,
                **expected,
            },
            now=now,
        )
        committed = self.store.commit(expected_ref_sha=ref, new_state=changed)
        readback_ref, readback_state = self.store.load()
        persisted = next((item.get("completion_evidence")
                          for item in readback_state.get("tasks", [])
                          if isinstance(item, dict) and item.get("task_id") == task_id), None)
        if persisted != changed["tasks"][[item.get("task_id") for item in changed["tasks"]].index(task_id)].get("completion_evidence"):
            raise RuntimeError("completion_attestation_readback_mismatch")
        if readback_ref != committed:
            raise RuntimeError("completion_attestation_readback_ref_mismatch")
        return committed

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

    def quarantine(self, *, task_id: str, owner: str, run_id: str, reason: str,
                   now: datetime | None = None) -> str:
        ref, state = self.store.load()
        changed = transition_quarantine(
            state, task_id=task_id, owner=owner, run_id=run_id,
            reason=reason, now=now,
        )
        committed = self.store.commit(expected_ref_sha=ref, new_state=changed)
        readback_ref, readback_state = self.store.load()
        persisted = next((item for item in readback_state.get("tasks", [])
                          if isinstance(item, dict) and item.get("task_id") == task_id), None)
        if readback_ref != committed or not isinstance(persisted, dict) or persisted.get("status") != "quarantined":
            raise RuntimeError("quarantine_readback_mismatch")
        return committed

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
