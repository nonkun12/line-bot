from __future__ import annotations

import hashlib
import json

import pytest

from scripts.orca_child_batch_reconcile import (
    ChildBatchReconcileError, reconcile_child_batch,
)


SHA = "a" * 40


def _baseline(path):
    path.write_text(json.dumps({
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }))
    return path


def _receipt(task, run, lease, status, digest):
    return {
        "task_id": task, "run_id": run, "lease_id": lease,
        "base_sha": SHA, "status": status, "evidence_sha256": digest,
    }


def _batch(failed_slot=None):
    children = {}
    for index, slot in enumerate(("1", "2", "3"), start=1):
        run, task, lease = str(7000 + index), f"task-{slot}", str(index) * 64
        if slot == failed_slot:
            worker_receipt = {
                "task_id": task, "base_sha": SHA,
                "result": {"status": "FAIL", "exit_code": 1},
            }
            digest = hashlib.sha256(json.dumps(
                worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            worker_result = {
                "task_id": task, "status": "FAIL", "exit_code": 1,
                "base_sha": SHA, "produced_sha": "b" * 40, "run_nonce": "c" * 32,
                "orca_lease": {"run_id": run, "lease_id": lease},
            }
            child_recovery = {
                "schema_version": 1, "tasks": {task: {"held": True}},
                "checkpoint": None,
            }
            status, queue_status = "FAILED", "failed"
        else:
            worker_receipt = None
            digest = hashlib.sha256(f"receipt-{slot}".encode()).hexdigest()
            worker_result = None
            child_recovery = {"schema_version": 1, "tasks": {}, "checkpoint": None}
            status, queue_status = "REVIEW_PENDING", "completed"
        children[slot] = {
            "run_id": run, "run_attempt": 1, "task_id": task, "lease_id": lease,
            "worker_status": status, "evidence_bundle_sha256": "e" * 64,
            "queue_receipt": _receipt(task, run, lease, queue_status, digest),
            "worker_result": worker_result, "worker_receipt": worker_receipt,
            "recovery_ai_state": child_recovery,
        }
    leases_by_slot = {
        slot: {
            "run_id": child["run_id"], "task_id": child["task_id"],
            "lease_id": child["lease_id"], "base_sha": SHA,
            "owner": "github-actions:orca-independent-worker",
        }
        for slot, child in children.items()
    }
    return {"schema_version": 1, "head_sha": SHA, "correlation_id": "d" * 32,
            "leases_by_slot": leases_by_slot, "children": children}


def _run(tmp_path, batch):
    baseline = _baseline(tmp_path / "recovery.json")
    return reconcile_child_batch(
        batch, recovery_state_path=baseline,
        results_path=tmp_path / "failures.jsonl",
        queue_path=tmp_path / "queue.json",
        summary_path=tmp_path / "summary.json",
    )


def test_reconciles_three_distinct_child_runs_and_receipts(tmp_path):
    summary = _run(tmp_path, _batch())
    assert summary["claimed"] == 3
    assert len(summary["worker_run_ids"]) == 3
    assert summary["failed_count"] == 0
    assert (tmp_path / "failures.jsonl").read_text() == ""
    assert len(json.loads((tmp_path / "queue.json").read_text())["results"]) == 3


def test_merges_only_exact_failed_child_recovery_record(tmp_path):
    summary = _run(tmp_path, _batch("2"))
    assert summary["failed_count"] == 1
    rows = [json.loads(line) for line in (tmp_path / "failures.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["task_id"] == "task-2"
    recovery = json.loads((tmp_path / "recovery.json").read_text())
    assert recovery["tasks"]["task-2"] == {"held": True}


def test_rejects_duplicate_run_or_task_identity(tmp_path):
    batch = _batch()
    duplicate_run_id = batch["children"]["2"]["run_id"]
    batch["children"]["3"]["run_id"] = duplicate_run_id
    batch["children"]["3"]["queue_receipt"]["run_id"] = duplicate_run_id
    batch["leases_by_slot"]["3"]["run_id"] = duplicate_run_id
    with pytest.raises(ChildBatchReconcileError, match="identity_reused"):
        _run(tmp_path, batch)


def test_rejects_receipt_binding_mismatch(tmp_path):
    batch = _batch()
    batch["children"]["1"]["queue_receipt"]["run_id"] = "99999"
    with pytest.raises(ChildBatchReconcileError, match="queue_receipt_mismatch"):
        _run(tmp_path, batch)


def test_rejects_recovery_snapshot_drift(tmp_path):
    batch = _batch("1")
    batch["children"]["1"]["recovery_ai_state"]["tasks"]["unrelated"] = {"held": True}
    with pytest.raises(ChildBatchReconcileError, match="snapshot_drift"):
        _run(tmp_path, batch)


def test_rejects_non_hex_queue_evidence_digest(tmp_path):
    batch = _batch()
    batch["children"]["1"]["queue_receipt"]["evidence_sha256"] = "z" * 64
    with pytest.raises(ChildBatchReconcileError, match="queue_receipt_mismatch"):
        _run(tmp_path, batch)


def test_rejects_failure_result_from_different_base_sha(tmp_path):
    batch = _batch("1")
    batch["children"]["1"]["worker_result"]["base_sha"] = "f" * 40
    with pytest.raises(ChildBatchReconcileError, match="failure_evidence_incomplete"):
        _run(tmp_path, batch)


def test_rejects_worker_receipt_from_different_task(tmp_path):
    batch = _batch("1")
    batch["children"]["1"]["worker_receipt"]["task_id"] = "other-task"
    with pytest.raises(ChildBatchReconcileError, match="failure_evidence_incomplete"):
        _run(tmp_path, batch)


def test_rejects_invalid_batch_head_sha(tmp_path):
    batch = _batch()
    batch["head_sha"] = "not-a-git-sha"
    with pytest.raises(ChildBatchReconcileError, match="batch_shape_invalid"):
        _run(tmp_path, batch)
