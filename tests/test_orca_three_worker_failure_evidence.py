from __future__ import annotations

import hashlib
import json

import pytest

from scripts.orca_three_worker_failure_evidence import (
    ThreeWorkerEvidenceError,
    validate_three_worker_bundle,
)


RUN = "51300000000"
ATTEMPT = 1
SHA = "a" * 40
STARTED = "2026-12-23T10:00:00Z"
OBSERVED = "2026-12-23T10:10:00Z"
TASKS = ("task-a", "task-b", "task-c")


def _put(path, value):
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _bundle(root):
    leases = {task: (str(i) * 64) for i, task in enumerate(TASKS, 1)}
    worker_ids = {task: str(9000000000 + i) for i, task in enumerate(TASKS, 1)}
    workers = {
        task: {"status": "REVIEW_PENDING", "lease_id": leases[task],
               "run_id": worker_ids[task], "run_attempt": 1, "slot": str(i),
               "child_archive_sha256": "e" * 64}
        for i, task in enumerate(TASKS, 1)
    }
    receipts = [{
        "task_id": task, "lease_id": leases[task], "run_id": worker_ids[task],
        "base_sha": SHA, "status": "completed", "evidence_sha256": str(i) * 64,
    } for i, task in enumerate(TASKS, 1)]
    _put(root / "orca-multi-lease-results.json", {
        "status": "FINISHED_WITH_ISOLATED_RESULTS", "claimed": 3, "workers": workers,
        "correlation_id": "d" * 32,
        "worker_slots": {task: str(i) for i, task in enumerate(TASKS, 1)},
        "worker_run_ids_by_task": worker_ids,
        "worker_run_attempts_by_task": {task: 1 for task in TASKS},
        "child_archive_sha256_by_task": {task: "e" * 64 for task in TASKS},
    })
    _put(root / "orca-multi-lease-queue.json", {"results": receipts})
    recovery = {
        "schema_version": 1, "checkpoint": {}, "tasks": {},
        "state_updated_at": "2026-12-23T10:05:00Z",
        "last_source_run": {"run_id": RUN, "run_attempt": ATTEMPT, "head_sha": SHA},
    }
    _put(root / "recovery-ai-state.json", recovery)
    _put(root / "recovery-ai-state-readback.json", {"recovery_ai": recovery})
    return leases, receipts, recovery


def test_three_worker_bundle_requires_three_distinct_receipts_and_writes_manifest(tmp_path):
    _bundle(tmp_path)
    manifest = validate_three_worker_bundle(
        tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
        source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
    )
    assert manifest["worker_run_ids"] == ["9000000001", "9000000002", "9000000003"]
    assert manifest["task_ids"] == list(TASKS)
    assert manifest["correlation_id"] == "d" * 32
    assert manifest["worker_slots"] == {task: str(i) for i, task in enumerate(TASKS, 1)}
    assert manifest["worker_run_attempts_by_task"] == {task: 1 for task in TASKS}
    assert (tmp_path / "orca-three-worker-failure-evidence-manifest.json").is_file()


def test_clean_three_worker_batch_does_not_require_recovery_ledger_write(tmp_path):
    _bundle(tmp_path)
    local_path = tmp_path / "recovery-ai-state.json"
    durable_path = tmp_path / "recovery-ai-state-readback.json"
    local = json.loads(local_path.read_text())
    durable = json.loads(durable_path.read_text())
    local.pop("last_source_run")
    durable["recovery_ai"].pop("last_source_run")
    _put(local_path, local)
    _put(durable_path, durable)
    manifest = validate_three_worker_bundle(
        tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
        source_run_attempt=ATTEMPT, source_run_sha=SHA,
        source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
    )
    assert manifest["worker_run_ids"] == ["9000000001", "9000000002", "9000000003"]


def test_failed_worker_requires_matching_canonical_recovery_readback(tmp_path):
    leases, receipts, recovery = _bundle(tmp_path)
    results = json.loads((tmp_path / "orca-multi-lease-results.json").read_text())
    results["workers"]["task-b"]["status"] = "FAILED"
    _put(tmp_path / "orca-multi-lease-results.json", results)
    receipts[1]["status"] = "failed"
    _put(tmp_path / "orca-multi-lease-queue.json", {"results": receipts})
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_recovery_failure_readback_mismatch"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_duplicate_worker_run_id_rejects_entire_batch(tmp_path):
    _, receipts, _ = _bundle(tmp_path)
    duplicate_run_id = receipts[1]["run_id"]
    receipts[2]["run_id"] = duplicate_run_id
    _put(tmp_path / "orca-multi-lease-queue.json", {"results": receipts})
    results_path = tmp_path / "orca-multi-lease-results.json"
    results = json.loads(results_path.read_text())
    results["workers"]["task-c"]["run_id"] = duplicate_run_id
    results["worker_run_ids_by_task"]["task-c"] = duplicate_run_id
    _put(results_path, results)
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_run_id_set_invalid"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_worker_receipt_must_match_exact_task_and_lease(tmp_path):
    _, receipts, _ = _bundle(tmp_path)
    receipts[0]["lease_id"] = "f" * 64
    _put(tmp_path / "orca-multi-lease-queue.json", {"results": receipts})
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_queue_receipt_missing_or_ambiguous"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_failed_worker_passes_only_with_exact_canonical_recovery_record(tmp_path):
    leases, receipts, recovery = _bundle(tmp_path)
    results = json.loads((tmp_path / "orca-multi-lease-results.json").read_text())
    results["workers"]["task-b"]["status"] = "FAILED"
    _put(tmp_path / "orca-multi-lease-results.json", results)

    worker_receipt = {"task_id": "task-b", "status": "FAIL", "base_sha": SHA}
    receipt_digest = hashlib.sha256(json.dumps(
        worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    receipts[1].update(status="failed", evidence_sha256=receipt_digest)
    _put(tmp_path / "orca-multi-lease-queue.json", {"results": receipts})

    local_record = {"held": True, "last_decision_action": "HOLD"}
    local_snapshot_path = tmp_path / "recovery-ai-state.json"
    local_snapshot = json.loads(local_snapshot_path.read_text())
    local_snapshot["tasks"]["task-b"] = local_record
    _put(local_snapshot_path, local_snapshot)
    evidence_bundle = {"task_id": "task-b", "base_sha": SHA, "reason": "test_failure"}
    evidence_bundle_digest = hashlib.sha256(json.dumps(
        evidence_bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    recovery["tasks"]["task-b"] = {
        **local_record,
        "source_failure_evidence": {
            "task_id": "task-b",
            "base_sha": SHA,
            "lease_id": leases["task-b"],
            "run_id": "9000000002",
            "queue_evidence_sha256": receipt_digest,
            "worker_receipt": worker_receipt,
            "worker_receipt_sha256": receipt_digest,
            "evidence_bundle": evidence_bundle,
            "evidence_bundle_sha256": evidence_bundle_digest,
        },
    }
    _put(tmp_path / "recovery-ai-state.json", local_snapshot)
    _put(tmp_path / "recovery-ai-state-readback.json", {"recovery_ai": recovery})

    manifest = validate_three_worker_bundle(
        tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
        source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
    )
    assert manifest["worker_run_ids"] == ["9000000001", "9000000002", "9000000003"]


def test_stale_canonical_readback_from_prior_attempt_is_rejected(tmp_path):
    _bundle(tmp_path)
    results_path = tmp_path / "orca-multi-lease-results.json"
    results = json.loads(results_path.read_text())
    results["workers"]["task-a"]["status"] = "FAILED"
    _put(results_path, results)
    durable_path = tmp_path / "recovery-ai-state-readback.json"
    durable = json.loads(durable_path.read_text())
    durable["recovery_ai"]["state_updated_at"] = "2026-12-23T09:00:00Z"
    _put(durable_path, durable)
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_readback_stale_or_future"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_readback_from_different_attempt_is_rejected_even_when_fresh(tmp_path):
    _bundle(tmp_path)
    results_path = tmp_path / "orca-multi-lease-results.json"
    results = json.loads(results_path.read_text())
    results["workers"]["task-a"]["status"] = "FAILED"
    _put(results_path, results)
    durable_path = tmp_path / "recovery-ai-state-readback.json"
    durable = json.loads(durable_path.read_text())
    durable["recovery_ai"]["last_source_run"]["run_attempt"] = ATTEMPT + 1
    _put(durable_path, durable)
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_readback_source_attempt_mismatch"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_synthetic_parent_slot_worker_id_is_rejected(tmp_path):
    _, receipts, _ = _bundle(tmp_path)
    receipts[0]["run_id"] = f"{RUN}:1"
    _put(tmp_path / "orca-multi-lease-queue.json", {"results": receipts})
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_queue_receipt_missing_or_ambiguous"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )


def test_child_archive_digest_and_run_attempt_are_bound_to_each_worker_row(tmp_path):
    _bundle(tmp_path)
    results_path = tmp_path / "orca-multi-lease-results.json"
    results = json.loads(results_path.read_text())
    results["child_archive_sha256_by_task"]["task-a"] = "f" * 64
    _put(results_path, results)
    with pytest.raises(ThreeWorkerEvidenceError, match="three_worker_lease_identity_invalid"):
        validate_three_worker_bundle(
            tmp_path, repository="nonkun12/line-bot", source_run_id=RUN,
            source_run_attempt=ATTEMPT, source_run_sha=SHA,
            source_run_started_at=STARTED, source_run_observed_at=OBSERVED,
        )
