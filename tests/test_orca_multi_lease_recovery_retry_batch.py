from __future__ import annotations

import base64
import json
import secrets
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_multi_lease_queue import claim_batch, fail_lease, new_state
from scripts.orca_multi_lease_recovery_retry_batch import (
    RecoveryRetryBatchError, consume_exact_three_worker_retry,
)
from scripts.orca_recovery_attestations import _RECEIPT_FIELDS

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
BASE = "a" * 40
TASK_IDS = ["task-a", "task-b", "task-c"]


class FakeStore:
    def __init__(self, state):
        self.state, self.ref_sha = state, "1" * 40
    def load(self):
        return self.ref_sha, self.state
    def commit(self, *, expected_ref_sha, new_state):
        if expected_ref_sha != self.ref_sha:
            raise RuntimeError("stale_ref")
        self.state, self.ref_sha = new_state, "2" * 40
        return self.ref_sha


def _signed_receipt(row, private):
    payload = {key: row[key] for key in _RECEIPT_FIELDS}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return {**row, "signature": base64.b64encode(private.sign(raw)).decode()}


def fixture():
    tasks = [{
        "task_id": task_id, "base_sha": BASE, "status": "queued",
        "attempts": 0, "max_attempts": 3, "active_lease_id": None,
        "instruction_sha256": "a" * 64, "allowed_paths": ["tests/test_example.py"],
        "approval": {"task_id": task_id, "base_sha": BASE, "approval_id": "approval-" + task_id},
    } for task_id in TASK_IDS]
    workers = [{
        "owner": "worker-" + task_id, "run_id": "700001-" + str(i),
        "source_run_id": "700001", "source_run_attempt": 2,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_repository": "nonkun12/line-bot",
    } for i, task_id in enumerate(TASK_IDS)]
    state, leases = claim_batch(
        new_state(tasks=tasks), expected_revision=0, workers=workers,
        approval_verifier=lambda *_: True, task_validator=lambda *_: True,
        now=NOW, task_ids=TASK_IDS,
    )
    for lease in leases:
        state = fail_lease(
            state, expected_revision=state["revision"], lease_id=lease["lease_id"],
            owner=lease["owner"], run_id=lease["run_id"], base_sha=BASE,
            evidence_sha256=("d" if lease["task_id"] == "task-a" else
                             "e" if lease["task_id"] == "task-b" else "f") * 64,
            retryable=False, now=NOW,
        )
    private = Ed25519PrivateKey.generate()
    public = {"test-key": base64.b64encode(private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)).decode()}
    results, failed, signed = [], [], []
    for lease in leases:
        task_id = lease["task_id"]
        result = next(x for x in state["results"] if x["task_id"] == task_id)
        results.append(result)
        failed.append({"task_id": task_id})
        signed.append(_signed_receipt({
            "schema_version": 1, "repository": "nonkun12/line-bot",
            "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
            "source_run_id": "700001", "source_run_attempt": 2,
            "task_id": task_id, "lease_id": lease["lease_id"], "base_sha": BASE,
            "instruction_sha256": "a" * 64, "allowed_paths": ["tests/test_example.py"],
            "result_status": "failed", "evidence_sha256": result["evidence_sha256"],
            "issued_at": "2026-12-31T09:59:00Z", "expires_at": "2026-12-31T10:49:00Z",
            "key_id": "test-key", "nonce": secrets.token_hex(16),
            "reason_code": "worker_failure_receipt",
        }, private))
    source = {"repository": "nonkun12/line-bot",
              "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
              "run_id": "700001", "run_attempt": 2, "base_sha": BASE}
    evidence = {"source": source, "queue": {"branch": "orca-state",
        "path": "state/multi-lease-queue.json", "revision": state["revision"],
        "ref_sha": "1" * 40}, "results": results}
    hold = {"status": "REVIEW_REQUIRED", "mode": "READ_ONLY", "source": source,
        "failed_receipts": failed, "retry_authorized": False,
        "hold_clear_authorized": False, "execution_authorized": False,
        "patch_authorized": False}
    bundle = {"source": {"repository": source["repository"], "workflow": source["workflow"],
        "source_run_id": source["run_id"], "source_run_attempt": source["run_attempt"],
        "source_sha": BASE}, "receipts": signed}
    return FakeStore(state), evidence, hold, bundle, public, private


def run(store, evidence, hold, bundle, public, private):
    return consume_exact_three_worker_retry(
        store=store, evidence=evidence, hold=hold, receipt_bundle=bundle,
        public_keys=public, private_key=private, key_id="test-key",
        repository="nonkun12/line-bot", source_run_id="700001",
        source_run_attempt=2, source_sha=BASE, artifact_sha256="b" * 64,
        recovery_evidence_sha256="c" * 64, now=NOW,
    )


def test_exact_three_failures_create_children_in_one_cas_and_preserve_parents():
    store, evidence, hold, bundle, public, private = fixture()
    result = run(store, evidence, hold, bundle, public, private)
    assert result["status"] == "THREE_SIGNED_CHILD_TASKS_QUEUED"
    assert result["queue_revision"] == 5
    assert result["workers_started"] is False
    assert len(result["parent_task_ids"]) == 3
    assert len(result["child_task_ids"]) == 3
    assert len(set(result["child_task_ids"])) == 3
    parents = [row for row in store.state["tasks"] if row["task_id"] in TASK_IDS]
    children = [row for row in store.state["tasks"] if row.get("recovery_parent_task_id")]
    assert len(parents) == len(children) == 3
    assert all(row["status"] == "failed" for row in parents)
    assert all(row["status"] == "queued" and row["attempts"] == 0
               and row["max_attempts"] == 1 for row in children)
    assert len(store.state["consumed_retry_approvals"]) == 3


def test_partial_batch_and_source_mismatch_fail_closed():
    store, evidence, hold, bundle, public, private = fixture()
    evidence["results"][0]["status"] = "completed"
    with pytest.raises(RecoveryRetryBatchError, match="task_outcomes"):
        run(store, evidence, hold, bundle, public, private)
    assert store.state["revision"] == 4
    store, evidence, hold, bundle, public, private = fixture()
    evidence["source"]["run_id"] = "700002"
    with pytest.raises(RecoveryRetryBatchError, match="source_evidence_identity"):
        run(store, evidence, hold, bundle, public, private)
    assert store.state["revision"] == 4
