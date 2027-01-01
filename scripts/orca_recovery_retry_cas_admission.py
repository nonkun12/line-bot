"""Atomic durable consumption of signed Recovery retry admissions.

This module grants no execution authority. It verifies the signed admission,
persists its one-time approval ID and nonce through the GitHub CAS store, and
returns only after the store confirms an exact read-back. Callers must keep
the production retry gate disabled until source evidence and human approval
are independently verified.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from scripts.orca_github_recovery_replay_store import (
    GitHubRecoveryReplayStateStore,
)
from scripts.orca_signed_retry_admission import (
    consume_signed_retry_admission,
)


def consume_and_persist_signed_retry_admission(
    store: GitHubRecoveryReplayStateStore,
    admission: dict[str, Any],
    expected_bindings: dict[str, Any],
    public_keys: dict[str, str],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify and durably consume exactly one approval using optimistic CAS.

    Any load, signature, replay, CAS, write, or read-back failure propagates
    as a fail-closed exception. A returned result proves persistence only;
    it is explicitly not permission to dispatch a retry or start a worker.
    """
    if not isinstance(store, GitHubRecoveryReplayStateStore):
        raise TypeError("recovery_cas_store_required")
    expected_blob_sha, current_state = store.load()
    updated_state = consume_signed_retry_admission(
        current_state, admission, expected_bindings, public_keys, now=now
    )
    commit_sha = store.commit(
        expected_blob_sha=expected_blob_sha,
        new_state=updated_state,
    )
    # The store performs its own exact read-back. Return identifiers only;
    # never return an execution-authorizing boolean.
    return {
        "status": "CONSUMED_DURABLY",
        "revision": updated_state["revision"],
        "approval_id": admission["approval_id"],
        "nonce": admission["nonce"],
        "commit_sha": commit_sha,
        "execution_authorized": False,
        "retry_dispatch_authorized": False,
    }
