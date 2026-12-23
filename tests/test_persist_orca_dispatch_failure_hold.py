from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.persist_orca_dispatch_failure_hold import (
    DispatchFailureHoldError, persist_dispatch_failure_hold,
)


SHA = "a" * 40


def _fixture(tmp_path: Path):
    durable = tmp_path / ".autonomous-loop-state.json"
    durable.write_text(json.dumps({
        "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        "unrelated": {"preserve": True},
    }), encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "correlation_id": "b" * 32,
        "parent_run_id": "9000",
        "parent_run_attempt": 2,
        "parent_sha": SHA,
        "reason_code": "child_runs_completion_timeout",
        "leases_by_slot": {
            str(i): {
                "task_id": f"task-{i}",
                "run_id": str(9100 + i),
                "lease_id": str(i) * 64,
                "base_sha": SHA,
                "expires_at": "2099-01-01T00:00:00Z",
                "attempt": 1,
                "owner": "github-actions:orca-independent-worker",
            }
            for i in (1, 2, 3)
        },
    }
    manifest_path = tmp_path / "failure.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    queue_path = tmp_path / "queue.json"
    leases = manifest["leases_by_slot"]
    queue = {
        "schema_version": 1, "revision": 1, "global_hold": False,
        "emergency_stop": False, "results": [],
        "tasks": [
            {
                "task_id": lease["task_id"], "status": "leased",
                "base_sha": SHA, "attempts": 1, "max_attempts": 3,
                "active_lease_id": lease["lease_id"],
            }
            for lease in leases.values()
        ],
        "leases": {lease["lease_id"]: lease for lease in leases.values()},
    }
    queue_path.write_text(json.dumps(queue), encoding="utf-8")
    return manifest_path, durable, manifest, queue_path


def test_persists_task_scoped_holds_without_fabricating_worker_receipts(tmp_path):
    manifest, durable, _, queue = _fixture(tmp_path)
    result = persist_dispatch_failure_hold(manifest, durable, queue)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    recovery = saved["recovery_ai"]
    assert result["status"] == "ORCHESTRATION_FAILURE_HOLD_PERSISTED"
    assert result["worker_failure_receipts_fabricated"] is False
    assert result["retry_authorized"] is False
    assert saved["unrelated"] == {"preserve": True}
    assert set(recovery["tasks"]) == {"task-1", "task-2", "task-3"}
    for record in recovery["tasks"].values():
        assert record["held"] is True
        assert record["hold_category"] == "unknown"
        assert record["last_decision_action"] == "HOLD"
        assert record["failure_provenance"]["source_run_id"] == 9000


@pytest.mark.parametrize("mutation", [
    lambda m: m.update(parent_run_id="parent:1"),
    lambda m: m.update(reason_code="unsafe reason with spaces"),
    lambda m: m["leases_by_slot"]["3"].update(run_id="9101"),
    lambda m: m["leases_by_slot"]["2"].update(base_sha="c" * 40),
    lambda m: m["leases_by_slot"]["1"].update(run_id="9000"),
])
def test_rejects_ambiguous_or_unbound_dispatch_failure_manifest(tmp_path, mutation):
    manifest_path, durable, manifest, queue = _fixture(tmp_path)
    mutation(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DispatchFailureHoldError):
        persist_dispatch_failure_hold(manifest_path, durable, queue)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["tasks"] == {}


def test_rejects_pre_cas_intent_when_queue_has_no_matching_leases(tmp_path):
    manifest, durable, _, queue = _fixture(tmp_path)
    empty_queue = {
        "schema_version": 1, "revision": 0, "global_hold": False,
        "emergency_stop": False, "tasks": [], "leases": {}, "results": [],
    }
    queue.write_text(json.dumps(empty_queue), encoding="utf-8")
    with pytest.raises(DispatchFailureHoldError, match="claimed_lease_not_present"):
        persist_dispatch_failure_hold(manifest, durable, queue)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["tasks"] == {}


def test_persists_holds_from_exact_expired_lease_receipts(tmp_path):
    manifest, durable, body, queue_path = _fixture(tmp_path)
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    for lease in body["leases_by_slot"].values():
        queue["leases"].pop(lease["lease_id"])
        task = next(row for row in queue["tasks"] if row["task_id"] == lease["task_id"])
        task["status"] = "failed"
        task["active_lease_id"] = None
        queue["results"].append({
            "lease_id": lease["lease_id"], "task_id": lease["task_id"],
            "owner": lease["owner"], "run_id": lease["run_id"],
            "base_sha": lease["base_sha"], "status": "expired",
            "evidence_sha256": hashlib.sha256(
                ("expired:" + lease["lease_id"]).encode("utf-8")
            ).hexdigest(),
            "recorded_at": "2026-12-24T00:00:00Z",
        })
    queue_path.write_text(json.dumps(queue), encoding="utf-8")
    result = persist_dispatch_failure_hold(manifest, durable, queue_path)
    assert result["status"] == "ORCHESTRATION_FAILURE_HOLD_PERSISTED"
    assert result["worker_failure_receipts_fabricated"] is False
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert all(row["held"] is True for row in saved["recovery_ai"]["tasks"].values())
