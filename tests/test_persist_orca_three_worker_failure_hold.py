import json
from pathlib import Path

import pytest

from scripts.persist_orca_three_worker_failure_hold import (
    ThreeWorkerHoldError,
    persist_three_worker_failure_holds,
)

REPO = "nonkun12/line-bot"
RUN = "50930000000"
ATTEMPT = 2
SHA = "a" * 40
TASK = "sample-failed-task"
LEASE = "b" * 64
WORKER = RUN + ":1"
QUEUE_DIGEST = "c" * 64


def _json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _fixture(tmp_path: Path):
    runtime = tmp_path / "runtime.json"
    queue = tmp_path / "queue.json"
    bindings = tmp_path / "bindings.json"
    local = tmp_path / "local.json"
    durable = tmp_path / "durable.json"
    _json(runtime, {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "workers": {TASK: {
            "status": "FAILED", "lease_id": LEASE, "worker_run_id": WORKER,
            "failure_reason_code": "provider_local_model_error",
        }},
        "execution_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    })
    _json(queue, {"results": [{
        "task_id": TASK, "status": "failed", "lease_id": LEASE,
        "run_id": WORKER, "base_sha": SHA, "evidence_sha256": QUEUE_DIGEST,
    }]})
    binding = {
        "schema_version": 1, "repository": REPO,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN, "source_run_attempt": ATTEMPT, "source_run_sha": SHA,
        "task_id": TASK, "worker_run_id": WORKER, "lease_id": LEASE,
        "queue_evidence_sha256": QUEUE_DIGEST,
    }
    _json(bindings, {"schema_version": 1, "source_failures": [binding]})
    _json(durable, {"schema_version": 1, "recovery_ai": {
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }})
    return runtime, queue, bindings, local, durable


def _persist(paths):
    runtime, queue, bindings, local, durable = paths
    return persist_three_worker_failure_holds(
        runtime_results_path=runtime, queue_path=queue, bindings_path=bindings,
        local_state_path=local, durable_state_path=durable, repository=REPO,
        source_run_id=RUN, source_run_attempt=ATTEMPT, source_run_sha=SHA,
    )


def test_exact_failed_worker_is_recorded_as_durable_non_retryable_hold(tmp_path):
    paths = _fixture(tmp_path)
    assert _persist(paths) == [TASK]
    local = json.loads(paths[3].read_text())
    durable = json.loads(paths[4].read_text())["recovery_ai"]
    record = durable["tasks"][TASK]
    assert record == local["tasks"][TASK]
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert record["source_failure_evidence"]["worker_run_id"] == WORKER
    assert record["source_failure_evidence"]["queue_evidence_sha256"] == QUEUE_DIGEST
    assert record["failure_provenance"]["source_run_attempt"] == ATTEMPT


@pytest.mark.parametrize("mutation", ["worker", "lease", "digest", "sha"])
def test_mismatched_runtime_or_queue_receipt_fails_closed(tmp_path, mutation):
    paths = _fixture(tmp_path)
    queue = json.loads(paths[1].read_text())
    if mutation == "worker":
        queue["results"][0]["run_id"] = RUN + ":2"
    elif mutation == "lease":
        queue["results"][0]["lease_id"] = "d" * 64
    elif mutation == "digest":
        queue["results"][0]["evidence_sha256"] = "e" * 64
    else:
        queue["results"][0]["base_sha"] = "f" * 40
    _json(paths[1], queue)
    with pytest.raises(ThreeWorkerHoldError):
        _persist(paths)
    assert TASK not in json.loads(paths[4].read_text())["recovery_ai"]["tasks"]


def test_provisional_or_unmapped_worker_is_not_persisted(tmp_path):
    paths = _fixture(tmp_path)
    runtime = json.loads(paths[0].read_text())
    runtime["workers"][TASK]["status"] = "PROVISIONAL_PENDING_REA"
    _json(paths[0], runtime)
    with pytest.raises(ThreeWorkerHoldError):
        _persist(paths)
    assert TASK not in json.loads(paths[4].read_text())["recovery_ai"]["tasks"]


def test_existing_durable_hold_with_different_source_binding_is_not_overwritten(tmp_path):
    paths = _fixture(tmp_path)
    durable = json.loads(paths[4].read_text())
    prior_fingerprint = "d" * 64
    durable["recovery_ai"]["tasks"][TASK] = {
        "held": True,
        "consecutive_failures": 1,
        "fingerprints": [prior_fingerprint],
        "last_fingerprint": prior_fingerprint,
        "last_category": "unknown",
        "last_decision_action": "HOLD",
        "last_decision_reason": "prior_hold",
        "hold_reason": "prior_hold",
        "hold_category": "unknown",
        "source_failure_evidence": {"schema_version": 1, "task_id": TASK},
    }
    _json(paths[4], durable)
    with pytest.raises(ThreeWorkerHoldError, match="existing_durable_hold_binding_conflict"):
        _persist(paths)



def test_unbound_quarantined_worker_still_gets_non_retryable_hold(tmp_path):
    paths = _fixture(tmp_path)
    runtime = json.loads(paths[0].read_text())
    runtime["workers"][TASK]["status"] = "QUARANTINED"
    _json(paths[0], runtime)
    _json(paths[1], {"results": []})
    binding = {
        "schema_version": 1, "repository": REPO,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN, "source_run_attempt": ATTEMPT,
        "source_run_sha": SHA, "task_id": TASK, "worker_run_id": WORKER,
        "lease_id": LEASE, "reason_code": "missing_or_mismatched_queue_receipt",
    }
    _json(paths[2], {
        "schema_version": 1, "source_failures": [], "unbound_failures": [binding],
    })
    assert _persist(paths) == [TASK]
    record = json.loads(paths[4].read_text())["recovery_ai"]["tasks"][TASK]
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert "source_failure_evidence" not in record



def test_provisional_rea_candidate_is_persisted_as_review_hold_without_retry_binding(tmp_path):
    paths = _fixture(tmp_path)
    runtime = json.loads(paths[0].read_text())
    candidate_sha = "e" * 40
    run_nonce = "f" * 32
    patch_sha = "a" * 64
    runtime["workers"][TASK] = {
        "status": "PROVISIONAL_PENDING_REA",
        "lease_id": LEASE,
        "worker_run_id": WORKER,
        "produced_sha": candidate_sha,
        "run_nonce": run_nonce,
        "patch_sha256": patch_sha,
    }
    _json(paths[0], runtime)
    _json(paths[1], {"results": []})
    review = {
        "schema_version": 1, "repository": REPO,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN, "source_run_attempt": ATTEMPT,
        "source_run_sha": SHA, "task_id": TASK, "worker_run_id": WORKER,
        "lease_id": LEASE, "candidate_sha": candidate_sha,
        "run_nonce": run_nonce, "patch_sha256": patch_sha,
        "reason_code": "provisional_rea_pending_review",
    }
    _json(paths[2], {
        "schema_version": 1, "source_failures": [],
        "unbound_failures": [], "review_holds": [review],
    })
    assert _persist(paths) == [TASK]
    record = json.loads(paths[4].read_text())["recovery_ai"]["tasks"][TASK]
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert record["hold_reason"] == "provisional_rea_pending_review"
    assert record["review_hold_provenance"]["candidate_sha"] == candidate_sha
    assert "source_failure_evidence" not in record
    assert record["consecutive_failures"] == 0
