import json
from pathlib import Path

import pytest

from scripts.persist_recovery_failure_hold import persist_failure_hold
from scripts.recovery_ai import RecoveryStore


def _fixture(tmp_path: Path):
    local_path = tmp_path / "recovery-local.json"
    store = RecoveryStore(local_path)
    decision = store.record_failure("task-failed", "invalid_task", failure_code="invalid_change_count")
    local = json.loads(local_path.read_text(encoding="utf-8"))

    durable_path = tmp_path / "durable.json"
    durable_path.write_text(json.dumps({
        "version": 1,
        "completed": ["prior-task"],
        "recovery_ai": {
            "schema_version": 1,
            "checkpoint": None,
            "tasks": {},
        },
        "self_improvement_history": [{"record_type": "cycle_memory", "outcome": "PASS"}],
    }), encoding="utf-8")

    row = {
        "task_id": "task-failed",
        "status": "FAIL",
        "exit_code": 1,
        "base_sha": "a" * 40,
        "produced_sha": "a" * 40,
        "run_nonce": "b" * 32,
        "failure_reason": "task_runtime_failed",
        "failure_code": "invalid_change_count",
        "execution_approval": {
            "gate": "PASS", "execution_authorized": True,
            "task_id": "task-failed", "base_sha": "a" * 40,
        },
        "rea": {
            "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": "a" * 40,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "recovery_ai": {
            "recorded": True, "status": "FAIL",
            "decision": {
                "action": decision.action, "reason": decision.reason,
                "task_id": decision.task_id, "fingerprint": decision.fingerprint,
                "consecutive_failures": decision.consecutive_failures,
                "requires_human": decision.requires_human,
            },
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": "HOLD", "next_action": "HOLD_FOR_REVIEW",
                "allow_continue": False, "task_id": "task-failed",
                "repair_executed": False,
            },
        },
    }
    results_path = tmp_path / "results.jsonl"
    results_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    return durable_path, local_path, results_path, local, row


def test_persists_only_matching_failure_hold_and_preserves_other_durable_state(tmp_path):
    durable, local, results, local_data, _ = _fixture(tmp_path)

    task_id = persist_failure_hold(durable, local, results)

    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert task_id == "task-failed"
    assert saved["recovery_ai"]["tasks"]["task-failed"] == local_data["tasks"]["task-failed"]
    assert saved["completed"] == ["prior-task"]
    assert saved["self_improvement_history"] == [{"record_type": "cycle_memory", "outcome": "PASS"}]
    assert saved["recovery_ai"]["tasks"]["task-failed"]["held"] is True
    assert saved["recovery_ai"]["state_updated_at"]


def test_readback_verification_requires_exact_durable_failure_record(tmp_path):
    durable, local, results, _, _ = _fixture(tmp_path)
    persist_failure_hold(durable, local, results)

    assert persist_failure_hold(durable, local, results, verify_only=True) == "task-failed"


def test_rejects_result_without_execution_and_read_only_review_evidence(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    row["rea"]["patch_authorized"] = True
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="REA evidence"):
        persist_failure_hold(durable, local, results)

    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["tasks"] == {}


def test_rejects_mismatch_between_result_and_local_recovery_hold(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    row["recovery_ai"]["decision"]["fingerprint"] = "c" * 64
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="local Recovery AI HOLD"):
        persist_failure_hold(durable, local, results)


def test_refuses_to_replace_existing_hold_with_nonheld_or_older_record(tmp_path):
    durable, local, results, local_data, _ = _fixture(tmp_path)
    state = json.loads(durable.read_text(encoding="utf-8"))
    state["recovery_ai"]["tasks"]["task-failed"] = {
        "held": True, "consecutive_failures": 3,
        "hold_reason": "previous_hold_requires_explicit_resume",
        "hold_category": "invalid_task", "fingerprints": ["d" * 64],
    }
    durable.write_text(json.dumps(state), encoding="utf-8")

    with pytest.raises(ValueError, match="move backwards"):
        persist_failure_hold(durable, local, results)


def test_rejects_result_with_failure_code_not_matching_persisted_code(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    row["failure_code"] = "invalid_change_count_repair_failed"
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="local Recovery AI HOLD"):
        persist_failure_hold(durable, local, results)


def test_persists_unclassified_failure_only_as_unknown_category_hold(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    local.write_text(json.dumps({
        "schema_version": 1, "tasks": {}, "checkpoint": None
    }), encoding="utf-8")
    store = RecoveryStore(local)
    decision = store.record_failure("task-failed", "unknown")
    local_data = json.loads(local.read_text(encoding="utf-8"))
    record = local_data["tasks"]["task-failed"]
    assert record["held"] is True
    assert record["last_category"] == "unknown"
    assert "last_failure_code" not in record
    local.write_text(json.dumps(local_data), encoding="utf-8")

    row.pop("failure_code")
    row["recovery_ai"]["decision"] = {
        "action": decision.action,
        "reason": decision.reason,
        "task_id": decision.task_id,
        "fingerprint": decision.fingerprint,
        "consecutive_failures": decision.consecutive_failures,
        "requires_human": decision.requires_human,
    }
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")

    assert persist_failure_hold(durable, local, results) == "task-failed"
    saved = json.loads(durable.read_text(encoding="utf-8"))
    saved_record = saved["recovery_ai"]["tasks"]["task-failed"]
    assert saved_record["held"] is True
    assert saved_record["last_category"] == "unknown"
    assert "last_failure_code" not in saved_record


def test_accepts_legacy_recovery_record_with_category_matching_failure_code(tmp_path):
    durable, local, results, _, _ = _fixture(tmp_path)
    local_data = json.loads(local.read_text(encoding="utf-8"))
    record = local_data["tasks"]["task-failed"]
    record.pop("last_failure_code", None)
    record["last_category"] = "invalid_task"
    local.write_text(json.dumps(local_data), encoding="utf-8")

    durable_data = json.loads(durable.read_text(encoding="utf-8"))
    durable_data["recovery_ai"]["tasks"]["task-failed"] = dict(record)
    durable.write_text(json.dumps(durable_data), encoding="utf-8")

    assert persist_failure_hold(durable, local, results, verify_only=True) == "task-failed"


def test_persists_invalid_evidence_hold_with_matching_canonical_failure_code(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    local.write_text(json.dumps({
        "schema_version": 1, "tasks": {}, "checkpoint": None
    }), encoding="utf-8")
    store = RecoveryStore(local)
    decision = store.record_failure("task-failed", "invalid_evidence")
    row["failure_reason"] = "goal_worker_candidate_evidence_invalid"
    row["failure_code"] = "invalid_failure_code_evidence"
    row["recovery_ai"]["decision"] = {
        "action": decision.action,
        "reason": decision.reason,
        "task_id": decision.task_id,
        "fingerprint": decision.fingerprint,
        "consecutive_failures": decision.consecutive_failures,
        "requires_human": decision.requires_human,
    }
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")

    assert persist_failure_hold(durable, local, results) == "task-failed"
    saved = json.loads(durable.read_text(encoding="utf-8"))
    record = saved["recovery_ai"]["tasks"]["task-failed"]
    assert record["held"] is True
    assert record["last_category"] == "invalid_evidence"
    assert "last_failure_code" not in record


def test_persists_new_failure_hold_after_previous_hold_was_reviewed_and_cleared(tmp_path):
    durable, local, results, local_data, _ = _fixture(tmp_path)
    task_id = "task-failed"
    new_record = local_data["tasks"][task_id]
    old_fingerprint = "c" * 64
    resumed_at = "2026-12-30T01:36:22.437299+00:00"
    new_record["fingerprints"] = [old_fingerprint, new_record["last_fingerprint"]]
    new_record["resume_requires_review"] = False
    new_record["resumed_at"] = resumed_at
    local.write_text(json.dumps(local_data), encoding="utf-8")

    durable_data = json.loads(durable.read_text(encoding="utf-8"))
    durable_data["recovery_ai"]["tasks"][task_id] = {
        "held": False,
        "consecutive_failures": 0,
        "fingerprints": [old_fingerprint],
        "last_fingerprint": old_fingerprint,
        "hold_reason": "repair_budget_exhausted",
        "hold_category": "unknown",
        "last_category": "unknown",
        "last_decision_action": "HOLD",
        "last_decision_reason": "repair_budget_exhausted",
        "resume_requires_review": False,
        "resumed_at": resumed_at,
    }
    durable.write_text(json.dumps(durable_data), encoding="utf-8")

    assert persist_failure_hold(durable, local, results) == task_id
    saved = json.loads(durable.read_text(encoding="utf-8"))
    record = saved["recovery_ai"]["tasks"][task_id]
    assert record["held"] is True
    assert record["hold_reason"] == new_record["hold_reason"]
    assert record["hold_category"] == new_record["hold_category"]
    assert record["fingerprints"] == [old_fingerprint, new_record["last_fingerprint"]]
    assert record["resume_requires_review"] is False
    assert record["resumed_at"] == resumed_at
