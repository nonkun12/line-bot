import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.orca_retry_admission import preflight_retry_admission
from scripts.persist_orca_three_worker_failure_hold import persist_three_worker_failure_holds

REPOSITORY = "nonkun12/line-bot"
RUN_ID = "50930000000"
ATTEMPT = 2
SOURCE_SHA = "a" * 40
TASK_ID = "e2e-failed-task"
LEASE_ID = "b" * 64
WORKER_RUN_ID = RUN_ID + ":2"
QUEUE_DIGEST = "c" * 64


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def test_three_worker_failure_to_durable_hold_to_retry_preflight(tmp_path):
    runtime = tmp_path / "runtime.json"
    queue = tmp_path / "queue.json"
    bindings = tmp_path / "bindings.json"
    local = tmp_path / "local-recovery.json"
    durable = tmp_path / "durable-readback.json"

    _write(runtime, {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "workers": {TASK_ID: {
            "status": "FAILED", "lease_id": LEASE_ID,
            "worker_run_id": WORKER_RUN_ID, "failure_reason_code": "unclassified",
        }},
        "execution_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    })
    _write(queue, {"results": [{
        "task_id": TASK_ID, "status": "failed", "lease_id": LEASE_ID,
        "run_id": WORKER_RUN_ID, "base_sha": SOURCE_SHA,
        "evidence_sha256": QUEUE_DIGEST,
    }]})
    binding = {
        "schema_version": 1, "repository": REPOSITORY,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN_ID, "source_run_attempt": ATTEMPT,
        "source_run_sha": SOURCE_SHA, "task_id": TASK_ID,
        "worker_run_id": WORKER_RUN_ID, "lease_id": LEASE_ID,
        "queue_evidence_sha256": QUEUE_DIGEST,
    }
    _write(bindings, {"schema_version": 1, "source_failures": [binding], "unbound_failures": []})
    _write(durable, {"schema_version": 1, "recovery_ai": {
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }})

    assert persist_three_worker_failure_holds(
        runtime_results_path=runtime, queue_path=queue, bindings_path=bindings,
        local_state_path=local, durable_state_path=durable,
        repository=REPOSITORY, source_run_id=RUN_ID,
        source_run_attempt=ATTEMPT, source_run_sha=SOURCE_SHA,
    ) == [TASK_ID]

    record = json.loads(durable.read_text())["recovery_ai"]["tasks"][TASK_ID]
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert record["source_failure_evidence"] == binding

    # The verifier callback stands in for the independently tested Sigstore
    # verifier; preflight still validates the durable hold and exact manifest.
    manifest = {
        "schema_version": 1,
        "source_repository": REPOSITORY,
        "source_run_id": int(RUN_ID),
        "source_run_attempt": ATTEMPT,
        "source_run_sha": SOURCE_SHA,
        "task_ids": [TASK_ID],
    }
    result = preflight_retry_admission(
        durable,
        identity={key: binding[key] for key in (
            "repository", "source_workflow_path", "source_run_id",
            "source_run_attempt", "source_run_sha", "task_id",
            "worker_run_id", "lease_id", "queue_evidence_sha256",
        )},
        verifier=lambda **kwargs: manifest,
        now=datetime.now(timezone.utc),
    )
    assert result["status"] == "VERIFIED_FOR_REVIEW"
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False

    changed = json.loads(durable.read_text())
    changed["recovery_ai"]["tasks"][TASK_ID]["source_failure_evidence"]["queue_evidence_sha256"] = "d" * 64
    _write(durable, changed)
    blocked = preflight_retry_admission(
        durable,
        identity={key: binding[key] for key in (
            "repository", "source_workflow_path", "source_run_id",
            "source_run_attempt", "source_run_sha", "task_id",
            "worker_run_id", "lease_id", "queue_evidence_sha256",
        )},
        verifier=lambda **kwargs: manifest,
        now=datetime.now(timezone.utc),
    )
    assert blocked["status"] == "HOLD"
    assert blocked["retry_authorized"] is False



def test_provisional_rea_hold_cannot_pass_retry_admission(tmp_path):
    runtime = tmp_path / "runtime.json"
    queue = tmp_path / "queue.json"
    bindings = tmp_path / "bindings.json"
    local = tmp_path / "local-recovery.json"
    durable = tmp_path / "durable-readback.json"
    candidate_sha, run_nonce, patch_sha = "e" * 40, "f" * 32, "a" * 64
    _write(runtime, {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "workers": {TASK_ID: {
            "status": "PROVISIONAL_PENDING_REA", "lease_id": LEASE_ID,
            "worker_run_id": WORKER_RUN_ID, "produced_sha": candidate_sha,
            "run_nonce": run_nonce, "patch_sha256": patch_sha,
        }},
        "execution_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    })
    _write(queue, {"results": []})
    review = {
        "schema_version": 1, "repository": REPOSITORY,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN_ID, "source_run_attempt": ATTEMPT,
        "source_run_sha": SOURCE_SHA, "task_id": TASK_ID,
        "worker_run_id": WORKER_RUN_ID, "lease_id": LEASE_ID,
        "candidate_sha": candidate_sha, "run_nonce": run_nonce,
        "patch_sha256": patch_sha, "reason_code": "provisional_rea_pending_review",
    }
    _write(bindings, {
        "schema_version": 1, "source_failures": [],
        "unbound_failures": [], "review_holds": [review],
    })
    _write(durable, {"schema_version": 1, "recovery_ai": {
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }})
    assert persist_three_worker_failure_holds(
        runtime_results_path=runtime, queue_path=queue, bindings_path=bindings,
        local_state_path=local, durable_state_path=durable,
        repository=REPOSITORY, source_run_id=RUN_ID,
        source_run_attempt=ATTEMPT, source_run_sha=SOURCE_SHA,
    ) == [TASK_ID]
    identity = {
        "repository": REPOSITORY,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN_ID, "source_run_attempt": ATTEMPT,
        "source_run_sha": SOURCE_SHA, "task_id": TASK_ID,
        "worker_run_id": WORKER_RUN_ID, "lease_id": LEASE_ID,
        "queue_evidence_sha256": QUEUE_DIGEST,
    }
    result = preflight_retry_admission(
        durable, identity=identity, verifier=lambda **kwargs: {},
        now=datetime.now(timezone.utc),
    )
    assert result["status"] == "HOLD"
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False
