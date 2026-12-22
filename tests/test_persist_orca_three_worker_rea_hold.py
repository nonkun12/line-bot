import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.orca_retry_admission import preflight_retry_admission
from scripts.persist_orca_three_worker_rea_hold import (
    ThreeWorkerRecoveryStateError,
    persist_three_worker_recovery_state,
)


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _fixture(tmp_path: Path):
    local = tmp_path / "local.json"
    finalizer = tmp_path / "finalizer.json"
    durable = tmp_path / "durable.json"
    tasks = {}
    results = []
    for index in range(1, 4):
        task_id = f"task-{index}"
        verification = {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": f"{index:x}" * 40,
            "candidate_branch": f"rea-candidate/{50940000000 + index}/task-{index}",
            "verification_run_id": 50940000000 + index,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
        record = {
            "held": True,
            "last_decision_action": "HOLD",
            "independent_verification": verification,
        }
        tasks[task_id] = record
        results.append({
            "task_id": task_id,
            "candidate_sha": verification["candidate_sha"],
            "candidate_branch": verification["candidate_branch"],
            "verification_run_id": verification["verification_run_id"],
            "recovery_ai": verification,
        })
    _write(local, {"schema_version": 1, "tasks": tasks, "checkpoint": None, "state_updated_at": datetime.now(timezone.utc).isoformat()})
    _write(finalizer, {
        "status": "THREE_TASKS_VERIFIED_PENDING_HUMAN_REVIEW",
        "results": results,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    })
    _write(durable, {"schema_version": 1, "recovery_ai": {
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }})
    return local, finalizer, durable


def test_three_worker_rea_review_holds_are_persisted_and_verified(tmp_path):
    local, finalizer, durable = _fixture(tmp_path)
    assert persist_three_worker_recovery_state(
        local_state_path=local, finalizer_result_path=finalizer,
        durable_state_path=durable,
    ) == ["task-1", "task-2", "task-3"]
    stored = json.loads(durable.read_text())["recovery_ai"]["tasks"]
    local_tasks = json.loads(local.read_text())["tasks"]
    assert stored == local_tasks
    assert persist_three_worker_recovery_state(
        local_state_path=local, finalizer_result_path=finalizer,
        durable_state_path=durable, verify_only=True,
    ) == ["task-1", "task-2", "task-3"]
    blocked = preflight_retry_admission(
        durable,
        identity={
            "repository": "nonkun12/line-bot",
            "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
            "source_run_id": "50940000001",
            "source_run_attempt": 1,
            "source_run_sha": "a" * 40,
            "task_id": "task-1",
            "worker_run_id": "50940000001:1",
            "lease_id": "b" * 64,
            "queue_evidence_sha256": "c" * 64,
        },
        verifier=lambda **kwargs: {},
        now=datetime.now(timezone.utc),
    )
    assert blocked["status"] == "HOLD"
    assert blocked["retry_authorized"] is False


def test_three_worker_rea_persistence_rejects_authority_escalation(tmp_path):
    local, finalizer, durable = _fixture(tmp_path)
    doc = json.loads(finalizer.read_text())
    doc["results"][0]["recovery_ai"]["merge_deploy_authorized"] = True
    _write(finalizer, doc)
    with pytest.raises(ThreeWorkerRecoveryStateError):
        persist_three_worker_recovery_state(
            local_state_path=local, finalizer_result_path=finalizer,
            durable_state_path=durable,
        )
    assert json.loads(durable.read_text())["recovery_ai"]["tasks"] == {}
