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


def _bind_worker_receipt(row):
    import hashlib
    receipt = {
        "task_id": row["task_id"],
        "base_sha": row["base_sha"],
        "instruction_sha256": "c" * 64,
        "allowed_paths": ["tests/"],
        "result": {"status": "FAIL", "exit_code": 1},
    }
    row["worker_receipt"] = receipt
    canonical = json.dumps(
        receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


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

    with pytest.raises(ValueError, match="local Recovery AI failure"):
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
    with pytest.raises(ValueError, match="local Recovery AI failure"):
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

    # The production workflow always supplies the Orca queue snapshot. An
    # unleased non-Orca HOLD must still be durable, but cannot gain retry evidence.
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps({"results": []}), encoding="utf-8")
    assert persist_failure_hold(
        durable, local, results, orca_queue_path=queue_path,
    ) == "task-failed"
    saved = json.loads(durable.read_text(encoding="utf-8"))
    saved_record = saved["recovery_ai"]["tasks"]["task-failed"]
    assert saved_record["held"] is True
    assert saved_record["last_category"] == "unknown"
    assert "last_failure_code" not in saved_record
    assert "source_failure_evidence" not in saved_record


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


def test_rejects_missing_or_mismatched_orca_receipt_before_persistence(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    lease_id = "f" * 64
    row["orca_lease"] = {"lease_id": lease_id, "run_id": "987654321"}
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps({"results": [{
        "task_id": "task-failed", "status": "failed",
        "lease_id": "e" * 64, "run_id": "987654321",
        "base_sha": "a" * 40, "evidence_sha256": "e" * 64,
    }]}), encoding="utf-8")

    with pytest.raises(ValueError, match="Orca source failure receipt"):
        persist_failure_hold(durable, local, results, orca_queue_path=queue_path)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["tasks"] == {}


def test_retryable_transient_failure_is_persisted_and_authorized_without_fake_test_ids(tmp_path):
    from scripts.recovery_ai_loop_adapter import record_loop_outcome

    durable, _, results, _, row = _fixture(tmp_path)
    local = tmp_path / "adapter-recovery.json"
    outcome = record_loop_outcome(local, {
        "task_id": "task-failed",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "provider_network_transient",
        "failure_code": "provider_network_transient",
        "base_sha": "a" * 40,
        "produced_sha": "a" * 40,
        "run_nonce": "b" * 32,
    })
    decision = outcome["decision"]
    assert decision["action"] == "RETRY"
    row["control_tower"]["orchestration"] = {
        "phase": "RECOVER", "next_action": "SCHEDULE_BOUNDED_RETRY",
        "allow_continue": False, "task_id": "task-failed",
        "repair_executed": False, "retry_executed": False,
    }
    row["failure_code"] = "provider_network_transient"
    row["recovery_ai"] = {
        "recorded": True, "status": "FAIL", "decision": decision,
    }
    lease_id = "f" * 64
    run_id = "987654321"
    row["orca_lease"] = {"lease_id": lease_id, "run_id": run_id}
    receipt_digest = _bind_worker_receipt(row)
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps({"results": [{
        "task_id": "task-failed", "status": "failed",
        "lease_id": lease_id, "run_id": run_id,
        "base_sha": "a" * 40, "evidence_sha256": receipt_digest,
    }]}), encoding="utf-8")

    assert persist_failure_hold(
        durable, local, results, orca_queue_path=queue_path,
    ) == "task-failed"
    durable_state = json.loads(durable.read_text(encoding="utf-8"))
    recovery_path = tmp_path / "durable-recovery.json"
    recovery_path.write_text(json.dumps(durable_state["recovery_ai"]), encoding="utf-8")
    retry = RecoveryStore(recovery_path).issue_retry_authorization(
        "task-failed", failing_tests=[], require_source_evidence=True,
    )
    assert retry.authorized is True
    assert retry.category == "network_transient"
    assert durable_state["recovery_ai"]["tasks"]["task-failed"]["held"] is False


def test_rejects_worker_receipt_bytes_that_do_not_match_queue_digest(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    lease_id = "f" * 64
    run_id = "987654321"
    row["orca_lease"] = {"lease_id": lease_id, "run_id": run_id}
    _bind_worker_receipt(row)
    row["worker_receipt"]["result"]["exit_code"] = 2
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps({"results": [{
        "task_id": "task-failed", "status": "failed",
        "lease_id": lease_id, "run_id": run_id,
        "base_sha": "a" * 40, "evidence_sha256": "e" * 64,
    }]}), encoding="utf-8")

    with pytest.raises(ValueError, match="worker receipt bytes"):
        persist_failure_hold(durable, local, results, orca_queue_path=queue_path)
    assert json.loads(durable.read_text(encoding="utf-8"))["recovery_ai"]["tasks"] == {}


def test_persists_source_failure_binding_only_for_matching_orca_receipt(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    lease_id = "f" * 64
    run_id = "987654321"
    row["orca_lease"] = {"lease_id": lease_id, "run_id": run_id}
    receipt_digest = _bind_worker_receipt(row)
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps({
        "results": [{
            "task_id": "task-failed", "status": "failed",
            "lease_id": lease_id, "run_id": run_id,
            "base_sha": "a" * 40, "evidence_sha256": receipt_digest,
        }]
    }), encoding="utf-8")

    assert persist_failure_hold(
        durable, local, results, orca_queue_path=queue_path,
    ) == "task-failed"
    saved = json.loads(durable.read_text(encoding="utf-8"))
    binding = saved["recovery_ai"]["tasks"]["task-failed"]["source_failure_evidence"]
    assert binding["lease_id"] == lease_id
    assert binding["run_id"] == run_id
    assert binding["queue_evidence_sha256"] == receipt_digest
    assert binding["worker_receipt"] == row["worker_receipt"]
    assert binding["worker_receipt_sha256"] == receipt_digest
    assert len(binding["evidence_bundle_sha256"]) == 64



def test_persists_and_reads_back_three_task_failure_batch_atomically(tmp_path):
    import copy

    durable, local, results, _, template = _fixture(tmp_path)
    store = RecoveryStore(local)
    rows = []
    receipts = []
    task_ids = ["task-failed", "task-failed-two", "task-failed-three"]
    for index, task_id in enumerate(task_ids):
        if index == 0:
            decision_data = template["recovery_ai"]["decision"]
        else:
            decision = store.record_failure(
                task_id, "invalid_task", failure_code="invalid_change_count"
            )
            decision_data = {
                "action": decision.action,
                "reason": decision.reason,
                "task_id": decision.task_id,
                "fingerprint": decision.fingerprint,
                "consecutive_failures": decision.consecutive_failures,
                "requires_human": decision.requires_human,
            }
        row = copy.deepcopy(template)
        row["task_id"] = task_id
        row["execution_approval"]["task_id"] = task_id
        row["control_tower"]["orchestration"]["task_id"] = task_id
        row["recovery_ai"]["decision"] = decision_data
        lease_id = f"{index + 1:064x}"
        run_id = f"three-worker-run-{index + 1}"
        row["orca_lease"] = {"lease_id": lease_id, "run_id": run_id}
        receipt_digest = _bind_worker_receipt(row)
        rows.append(row)
        receipts.append({
            "task_id": task_id,
            "status": "failed",
            "lease_id": lease_id,
            "run_id": run_id,
            "base_sha": "a" * 40,
            "evidence_sha256": receipt_digest,
        })

    results.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )
    queue_path = tmp_path / "three-worker-orca-queue.json"
    queue_path.write_text(json.dumps({"results": receipts}), encoding="utf-8")

    expected = ",".join(task_ids)
    assert persist_failure_hold(
        durable, local, results, orca_queue_path=queue_path,
    ) == expected

    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert set(saved["recovery_ai"]["tasks"]) == set(task_ids)
    for task_id in task_ids:
        record = saved["recovery_ai"]["tasks"][task_id]
        assert record["held"] is True
        binding = record["source_failure_evidence"]
        assert binding["task_id"] == task_id
        assert binding["lease_id"] in {receipt["lease_id"] for receipt in receipts}

    assert persist_failure_hold(
        durable, local, results, orca_queue_path=queue_path, verify_only=True,
    ) == expected
    reread = json.loads(durable.read_text(encoding="utf-8"))
    assert reread["recovery_ai"]["tasks"] == saved["recovery_ai"]["tasks"]


def test_timeout_without_complete_orca_receipt_cannot_be_persisted(tmp_path):
    durable, local, results, _, row = _fixture(tmp_path)
    row["status"] = "TIMEOUT"
    row["recovery_ai"]["status"] = "TIMEOUT"
    results.write_text(json.dumps(row) + "\\n", encoding="utf-8")
    with pytest.raises(ValueError, match="TIMEOUT persistence requires"):
        persist_failure_hold(durable, local, results)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["tasks"] == {}


def test_durable_failure_record_is_bound_to_exact_source_run_attempt(tmp_path):
    durable, local, results, _, _ = _fixture(tmp_path)
    identity = {
        "source_run_id": "51300000000",
        "source_run_attempt": 2,
        "source_run_sha": "a" * 40,
    }
    persist_failure_hold(durable, local, results, **identity)
    saved = json.loads(durable.read_text(encoding="utf-8"))
    assert saved["recovery_ai"]["last_source_run"] == {
        "run_id": "51300000000",
        "run_attempt": 2,
        "head_sha": "a" * 40,
    }
    assert persist_failure_hold(durable, local, results, verify_only=True, **identity) == "task-failed"
    with pytest.raises(ValueError, match="source run identity read-back mismatch"):
        persist_failure_hold(
            durable, local, results, verify_only=True,
            source_run_id="51300000000", source_run_attempt=1, source_run_sha="a" * 40,
        )
