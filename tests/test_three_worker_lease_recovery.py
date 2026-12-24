from __future__ import annotations

import hashlib
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.orca_multi_lease_queue import (
    MultiLeaseError,
    claim_batch,
    complete_lease,
    fail_lease,
    new_state,
)
from scripts.orca_multi_lease_store import SQLiteMultiLeaseStore


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


def _task(task_id: str) -> dict:
    return {
        "task_id": task_id,
        "base_sha": BASE,
        "status": "queued",
        "attempts": 0,
        "max_attempts": 2,
        "active_lease_id": None,
        "approval": {
            "task_id": task_id,
            "base_sha": BASE,
            "approval_id": "test-only-" + task_id,
        },
    }


def _claim(store: SQLiteMultiLeaseStore, workers: list[dict]) -> list[dict]:
    snapshot = store.snapshot()
    claims: list[dict] = []

    def transition(state: dict) -> dict:
        updated, leases = claim_batch(
            state,
            expected_revision=state["revision"],
            workers=workers,
            approval_verifier=lambda _approval, _task: True,
            task_validator=lambda _task: True,
            now=NOW,
        )
        claims.extend(leases)
        return updated

    store.transact(expected_revision=snapshot["revision"], transition=transition)
    return claims


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def test_three_worker_failure_releases_lease_for_isolated_reclaim(tmp_path: Path) -> None:
    store = SQLiteMultiLeaseStore(
        str(tmp_path / "leases.sqlite3"),
        new_state(tasks=[_task("goal-a"), _task("goal-b"), _task("goal-c")]),
    )
    initial = _claim(store, [
        {"owner": "worker-a", "run_id": "parallel-run", "source_run_id": "515000", "source_run_attempt": 1},
        {"owner": "worker-b", "run_id": "parallel-run", "source_run_id": "515000", "source_run_attempt": 1},
        {"owner": "worker-c", "run_id": "parallel-run", "source_run_id": "515000", "source_run_attempt": 1},
    ])
    by_task = {lease["task_id"]: lease for lease in initial}
    assert set(by_task) == {"goal-a", "goal-b", "goal-c"}

    failed_lease = by_task["goal-b"]
    snapshot = store.snapshot()
    store.transact(
        expected_revision=snapshot["revision"],
        transition=lambda state: fail_lease(
            state,
            expected_revision=state["revision"],
            lease_id=failed_lease["lease_id"],
            owner=failed_lease["owner"],
            run_id=failed_lease["run_id"],
            base_sha=failed_lease["base_sha"],
            evidence_sha256=_digest("worker-b-failed"),
            retryable=True,
            now=NOW,
        ),
    )

    after_failure = store.snapshot()
    task_b = next(task for task in after_failure["tasks"] if task["task_id"] == "goal-b")
    assert task_b["status"] == "queued"
    assert task_b["attempts"] == 1
    assert task_b["active_lease_id"] is None
    assert failed_lease["lease_id"] not in after_failure["leases"]
    assert {lease["task_id"] for lease in after_failure["leases"].values()} == {"goal-a", "goal-c"}

    reclaimed = _claim(store, [{"owner": "worker-recovery", "run_id": "recovery-run", "source_run_id": "515000", "source_run_attempt": 1}])
    assert len(reclaimed) == 1
    replacement = reclaimed[0]
    assert replacement["task_id"] == "goal-b"
    assert replacement["owner"] == "worker-recovery"
    assert replacement["run_id"] == "recovery-run"
    assert replacement["base_sha"] == BASE
    assert replacement["attempt"] == 2
    assert replacement["lease_id"] != failed_lease["lease_id"]

    snapshot = store.snapshot()
    with pytest.raises(MultiLeaseError, match="lease_not_found"):
        complete_lease(
            snapshot,
            expected_revision=snapshot["revision"],
            lease_id=failed_lease["lease_id"],
            owner=failed_lease["owner"],
            run_id=failed_lease["run_id"],
            base_sha=failed_lease["base_sha"],
            evidence_sha256=_digest("stale-worker"),
            now=NOW,
        )

    snapshot = store.snapshot()
    completed = store.transact(
        expected_revision=snapshot["revision"],
        transition=lambda state: complete_lease(
            state,
            expected_revision=state["revision"],
            lease_id=replacement["lease_id"],
            owner=replacement["owner"],
            run_id=replacement["run_id"],
            base_sha=replacement["base_sha"],
            evidence_sha256=_digest("recovery-worker-pass"),
            now=NOW,
        ),
    )
    final_b = next(task for task in completed["tasks"] if task["task_id"] == "goal-b")
    assert final_b["status"] == "review_pending"
    assert final_b["attempts"] == 2
    assert {lease["task_id"] for lease in completed["leases"].values()} == {"goal-a", "goal-c"}
    assert [result["status"] for result in completed["results"]] == ["failed", "completed"]
    assert completed["revision"] == 4
