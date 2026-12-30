"""Regression tests for the distributed-loop Recovery AI adapter."""
import json

import pytest

from scripts.recovery_ai import RecoveryStateError, RecoveryStore
from scripts.recovery_ai_loop_adapter import record_loop_outcome


def test_verified_pass_is_recorded_and_resets_streak(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-a", "timeout")
    result = record_loop_outcome(path, {
        "task_id": "task-a", "status": "PASS", "exit_code": 0, "failure_reason": "",
        "base_sha": "a" * 40, "produced_sha": "b" * 40, "run_nonce": "c" * 32
    })
    # RAG advisory metadata may be added without changing the stable outcome contract.
    assert result["recorded"] is True
    assert result["status"] == "PASS"
    assert result["verified"] is True
    assert store.task_status("task-a")["consecutive_failures"] == 0


def test_timeout_is_bounded_repair_decision_and_does_not_execute_repair(tmp_path):
    result = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-a", "status": "TIMEOUT", "exit_code": 1, "failure_reason": "task_timeout"
    })
    assert result["decision"]["action"] == "REPAIR_ONCE"
    assert result["decision"]["reason"] == "bounded_repair_attempt"


def test_invalid_evidence_holds_for_human_review(tmp_path):
    result = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-a", "status": "FAIL", "exit_code": 1,
        "failure_reason": "summary_test_evidence_missing_or_invalid"
    })
    assert result["decision"]["action"] == "HOLD"
    assert result["decision"]["requires_human"] is True


def test_corrupt_recovery_state_fails_closed(tmp_path):
    path = tmp_path / "recovery.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(RecoveryStateError):
        record_loop_outcome(path, {
            "task_id": "task-a", "status": "FAIL", "exit_code": 1, "failure_reason": "unknown"
        })


def test_queue_summary_without_task_id_is_not_recorded(tmp_path):
    assert record_loop_outcome(tmp_path / "recovery.json", {
        "status": "NOT_RUN", "exit_code": 78, "failure_reason": "queue_empty"
    }) == {"recorded": False, "reason": "no_task_id"}


def test_success_without_current_run_identity_is_held(tmp_path):
    path = tmp_path / "recovery.json"
    result = record_loop_outcome(path, {
        "task_id": "task-a", "status": "PASS", "exit_code": 0, "failure_reason": ""
    })
    assert result["recorded"] is True
    assert result["decision"]["action"] == "HOLD"
    assert result["decision"]["requires_human"] is True
    assert RecoveryStore(path).task_status("task-a")["consecutive_failures"] == 1


def test_verified_no_change_does_not_reset_failure_streak(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-a", "timeout")
    result = record_loop_outcome(path, {
        "task_id": "task-a", "status": "NO_CHANGE", "exit_code": 0, "failure_reason": "no_change",
        "base_sha": "a" * 40, "produced_sha": "a" * 40, "run_nonce": "b" * 32
    })
    # NO_CHANGE is reported with exact identity but is not persisted as success.
    assert result["recorded"] is True
    assert result["status"] == "NO_CHANGE"
    assert result["verified"] is True
    assert result["state_updated"] is False
    assert store.task_status("task-a")["consecutive_failures"] == 1


def test_verified_no_change_preserves_existing_hold(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-a", "security_violation")
    before = store.task_status("task-a")
    result = record_loop_outcome(path, {
        "task_id": "task-a", "status": "NO_CHANGE", "exit_code": 0, "failure_reason": "no_change",
        "base_sha": "a" * 40, "produced_sha": "a" * 40, "run_nonce": "b" * 32
    })
    after = store.task_status("task-a")
    assert result["status"] == "NO_CHANGE"
    assert result["state_updated"] is False
    assert after == before
    assert after["held"] is True


def test_state_write_failure_fails_closed_and_preserves_previous_state(tmp_path, monkeypatch):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-existing", "timeout")
    before = json.loads(path.read_text(encoding="utf-8"))

    def fail_replace(_source, _destination):
        raise OSError("simulated disk failure")

    monkeypatch.setattr("scripts.recovery_ai.os.replace", fail_replace)
    with pytest.raises(RecoveryStateError, match="persistence failed"):
        record_loop_outcome(path, {
            "task_id": "task-new",
            "status": "FAIL",
            "exit_code": 1,
            "failure_reason": "timeout",
        })

    assert json.loads(path.read_text(encoding="utf-8")) == before
    assert store.task_status("task-existing")["consecutive_failures"] == 1
    assert store.task_status("task-new") == {}


def test_success_without_run_identity_invalidates_task_result(tmp_path):
    result_payload = {
        "task_id": "task-a",
        "status": "PASS",
        "exit_code": 0,
        "failure_reason": "",
    }
    outcome = record_loop_outcome(tmp_path / "recovery.json", result_payload)
    assert outcome["decision"]["action"] == "HOLD"
    assert result_payload["status"] == "FAIL"
    assert result_payload["exit_code"] == 1
    assert result_payload["failure_reason"] == "recovery_ai_invalid_evidence"


def test_all_pending_tasks_held_is_blocked_not_completed():
    from scripts.run_minimal_autonomous_loop import classify_final_outcome

    assert classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        all_tasks_held=True,
    ) == ("BLOCKED", "all_pending_tasks_held")


def test_held_task_classifier_fails_closed_on_post_run_gate_error():
    from scripts.run_minimal_autonomous_loop import classify_final_outcome

    assert classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="failure",
        sheets_outcome="success",
        all_tasks_held=True,
    ) == ("BLOCKED", "held_queue_post_run_gate_failed:state")


def test_failed_recovery_state_persistence_blocks_final_completion():
    from scripts.run_minimal_autonomous_loop import classify_final_outcome

    assert classify_final_outcome(
        ["PASS"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="failure",
    ) == ("FAILED", "post_run_gate_failed:recovery_ai_persistence")



def test_rag_connection_records_sanitized_outcomes_and_reads_prior_history(tmp_path, monkeypatch):
    db_path = tmp_path / "recovery-rag.sqlite3"
    monkeypatch.setenv("RECOVERY_RAG_DB_PATH", str(db_path))
    monkeypatch.setenv("RECOVERY_RAG_NAMESPACE", "test-loop")

    first = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-rag-a", "status": "TIMEOUT", "exit_code": 1,
        "failure_reason": "task_timeout; never store this raw message",
    })
    second = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-rag-b", "status": "TIMEOUT", "exit_code": 1,
        "failure_reason": "task_timeout",
    })

    assert first["decision"]["action"] == "REPAIR_ONCE"
    assert first["recovery_rag"]["recorded"] is True
    assert second["recovery_rag"]["recorded"] is True
    assert second["recovery_rag"]["prior_matches"] == 1
    from rag_store import RagStore
    stored = RagStore(db_path).search(namespace="test-loop", query="timeout", limit=5)
    assert len(stored) == 2
    assert all("never store this raw message" not in item["content"] for item in stored)


def test_rag_storage_failure_does_not_change_recovery_ai_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOVERY_RAG_DB_PATH", str(tmp_path / "recovery-rag.sqlite3"))

    def fail_record(*args, **kwargs):
        raise OSError("raw private path should not be returned")

    monkeypatch.setattr("scripts.recovery_rag.record_outcome", fail_record)
    outcome = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-rag-failure", "status": "TIMEOUT", "exit_code": 1,
        "failure_reason": "task_timeout",
    })

    assert outcome["decision"]["action"] == "REPAIR_ONCE"
    assert outcome["recovery_rag"] == {"recorded": False, "error": "OSError"}


@pytest.mark.parametrize("failure_reason", [
    "control_tower_gate:task_definition_mismatch",
    "control_tower_rea:scanner_blocked",
    "control_tower_head_changed",
])
def test_preflight_blocked_does_not_increment_recovery_failure_streak(tmp_path, failure_reason):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-a", "timeout")
    before = store.task_status("task-a")

    outcome = record_loop_outcome(path, {
        "task_id": "task-a",
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": failure_reason,
    })

    assert outcome == {
        "recorded": False,
        "reason": "preflight_blocked_not_task_failure",
    }
    assert store.task_status("task-a") == before


def test_unclassified_runtime_failure_is_held_without_repair_authorization(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-unknown",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "task_runtime_failed",
    })

    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] == "HOLD"
    assert outcome["decision"]["requires_human"] is True
    assert outcome["decision"]["consecutive_failures"] == 1
    record = RecoveryStore(path).task_status("task-unknown")
    assert record["last_category"] == "unknown"
    assert record["held"] is True
    assert "task_runtime_failed" not in json.dumps(record)


@pytest.mark.parametrize(
    "failure_reason,expected_code",
    [
        (
            "append_only_test_retry_failed:LocalModelError:local_model_error=local_model_request_TimeoutError",
            "provider_network_transient",
        ),
        (
            "append_only_test_retry_failed:LocalModelError:local_model_error=local_model_http_503",
            "provider_service_unavailable",
        ),
        (
            "append_only_test_retry_failed:LocalModelError:local_model_response_content_missing",
            "provider_local_model_error",
        ),
    ],
)
def test_local_model_failures_are_classified_for_retry_or_fail_closed_hold(
    tmp_path, failure_reason, expected_code
):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-local-model",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": failure_reason,
    })

    assert outcome["recorded"] is True
    assert RecoveryStore(path).task_status("task-local-model")["last_failure_code"] == expected_code
    if expected_code in {"provider_network_transient", "provider_service_unavailable"}:
        assert outcome["decision"]["action"] == "RETRY"
    else:
        assert outcome["decision"]["action"] == "HOLD"
        assert outcome["decision"]["requires_human"] is True


def test_real_task_failure_still_increments_recovery_failure_streak(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-a",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "task_runtime_failed",
    })
    assert outcome["recorded"] is True
    assert outcome["decision"]["consecutive_failures"] == 1

@pytest.mark.parametrize("boolean_exit_code", [False, True])
def test_boolean_exit_code_never_resets_recovery_failure_streak(tmp_path, boolean_exit_code):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-bool", "timeout")
    before = store.task_status("task-bool")["consecutive_failures"]

    result_payload = {
        "task_id": "task-bool",
        "status": "PASS",
        "exit_code": boolean_exit_code,
        "failure_reason": "",
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "run_nonce": "c" * 32,
    }
    outcome = record_loop_outcome(path, result_payload)

    assert outcome["recorded"] is True
    assert outcome["status"] == "FAIL"
    assert result_payload["status"] == "FAIL"
    assert result_payload["exit_code"] == 1
    assert result_payload["failure_reason"] == "recovery_ai_invalid_evidence"
    assert store.task_status("task-bool")["consecutive_failures"] == before + 1

def test_noncanonical_uppercase_sha_does_not_reset_recovery_failure_streak(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-sha", "timeout")
    before = store.task_status("task-sha")["consecutive_failures"]

    result_payload = {
        "task_id": "task-sha",
        "status": "PASS",
        "exit_code": 0,
        "failure_reason": "",
        "base_sha": "A" * 40,
        "produced_sha": "B" * 40,
        "run_nonce": "c" * 32,
    }
    outcome = record_loop_outcome(path, result_payload)

    assert outcome["recorded"] is True
    assert outcome["status"] == "FAIL"
    assert result_payload["status"] == "FAIL"
    assert result_payload["failure_reason"] == "recovery_ai_invalid_evidence"
    assert store.task_status("task-sha")["consecutive_failures"] == before + 1


def test_verified_success_persists_exact_run_identity(tmp_path):
    path = tmp_path / "recovery.json"
    payload = {
        "task_id": "task-bound", "status": "PASS", "exit_code": 0,
        "failure_reason": "", "base_sha": "a" * 40,
        "produced_sha": "b" * 40, "run_nonce": "c" * 32,
    }
    outcome = record_loop_outcome(path, payload)
    expected = {
        "task_id": "task-bound", "base_sha": "a" * 40,
        "produced_sha": "b" * 40, "run_nonce": "c" * 32,
    }
    assert outcome["evidence"] == expected
    assert RecoveryStore(path).task_status("task-bound")["last_success_evidence"] == expected


def test_recovery_store_rejects_success_evidence_for_another_task(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    with pytest.raises(ValueError, match="task identity mismatch"):
        store.record_success("task-a", verified=True, evidence={
            "task_id": "task-b", "base_sha": "a" * 40,
            "produced_sha": "b" * 40, "run_nonce": "c" * 32,
        })


@pytest.mark.parametrize(
    ("failure_code", "expected_category"),
    [
        ("invalid_change_count", "invalid_task"),
        ("invalid_change_count_repair_failed", "invalid_task"),
        ("append_only_test_anchor_or_size_invalid", "invalid_task"),
        ("existing_test_modified_repair_failed", "security_violation"),
    ],
)
def test_allowlisted_planner_failure_code_triggers_immediate_hold(
    tmp_path, failure_code, expected_category
):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-invalid-plan",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "task_runtime_failed",
        "failure_code": failure_code,
    })

    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] == "HOLD"
    assert outcome["decision"]["requires_human"] is True
    record = RecoveryStore(path).task_status("task-invalid-plan")
    assert record["last_category"] == expected_category
    assert record["last_failure_code"] == failure_code
    assert record["held"] is True


@pytest.mark.parametrize("bad_code", ["bogus", None, [], {"code": "sha_mismatch"}, "invalid_failure_code_evidence"])
def test_success_with_any_present_failure_code_is_invalid_evidence(tmp_path, bad_code):
    path = tmp_path / "recovery.json"
    payload = {
        "task_id": "task-contradictory-success",
        "status": "PASS",
        "exit_code": 0,
        "failure_reason": "",
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "run_nonce": "c" * 32,
        "failure_code": bad_code,
    }
    outcome = record_loop_outcome(path, payload)
    assert outcome["recorded"] is True
    assert outcome["status"] == "FAIL"
    assert outcome["decision"]["action"] == "HOLD"
    assert outcome["decision"]["requires_human"] is True
    assert payload["status"] == "FAIL"
    assert payload["failure_code"] == "invalid_failure_code_evidence"


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("STOPPED", "stop_requested_during_task"),
        ("STOPPED", "stop_requested_after_task"),
        ("PASS", "stop_requested_after_task"),
    ],
)
def test_operator_stop_is_not_recorded_as_task_failure(tmp_path, status, reason):
    path = tmp_path / "recovery.json"
    result = record_loop_outcome(path, {
        "task_id": "task-operator-stop",
        "status": status,
        "exit_code": 0 if status == "PASS" else 130,
        "failure_reason": reason,
    })
    assert result == {"recorded": False, "reason": "operator_stop_not_task_failure"}
    assert not path.exists()

def test_stop_requested_token_inside_other_failure_reason_is_not_operator_stop(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-stop-token-in-diagnostic",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "task_error:stop_requested_marker",
    })
    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] == "HOLD"
    assert RecoveryStore(path).task_status("task-stop-token-in-diagnostic")["last_category"] == "unknown"
    assert RecoveryStore(path).task_status("task-stop-token-in-diagnostic")["held"] is True

def test_provider_json_validation_failure_is_recorded_as_provider_error(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-provider",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "BadRequestError: status=400 code=json_validate_failed",
        "failure_code": "provider_request_invalid",
    })
    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] == "HOLD"
    assert RecoveryStore(path).task_status("task-provider")["last_category"] == "provider_error"



def test_validated_guarded_gate_block_does_not_increment_failure_streak(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-gate", "timeout")
    before = store.task_status("task-gate")
    result = record_loop_outcome(path, {
        "task_id": "task-gate", "status": "BLOCKED", "exit_code": 81,
        "failure_reason": "guarded_runtime_gate:execution_approval:approval_missing",
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": "execution_approval",
            "reason_code": "approval_missing", "exit_code": 81,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    })
    assert result == {"recorded": False, "reason": "preflight_blocked_not_task_failure"}
    assert store.task_status("task-gate") == before


@pytest.mark.parametrize(
    "exit_code,gate_name,reason_code,failure_reason",
    [
        (81, "emergency_stop", "approval_missing",
         "guarded_runtime_gate:execution_approval:approval_missing"),
        (82, "emergency_stop", "emergency_stop_active",
         "guarded_runtime_gate:emergency_stop:emergency_stop_active:forged"),
        (1, "execution_approval", "approval_missing",
         "guarded_runtime_gate:execution_approval:approval_missing"),
    ],
)
def test_malformed_guarded_gate_block_is_counted_as_invalid_evidence(
    tmp_path, exit_code, gate_name, reason_code, failure_reason
):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-forged-gate",
        "status": "BLOCKED",
        "exit_code": exit_code,
        "failure_reason": failure_reason,
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": gate_name,
            "reason_code": reason_code, "exit_code": 81,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    })
    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] in {"REPAIR_ONCE", "HOLD"}
    assert RecoveryStore(path).task_status("task-forged-gate")["consecutive_failures"] == 1


def test_final_outcome_preserves_gate_blocked_and_real_fail_wins():
    from scripts.run_minimal_autonomous_loop import classify_final_outcome

    common = dict(loop_outcome="success", publish_outcome="success",
                  state_outcome="success", sheets_outcome="success")
    assert classify_final_outcome(["BLOCKED"], **common) == (
        "BLOCKED", "task_execution_gate_blocked"
    )
    assert classify_final_outcome(["BLOCKED", "FAIL"], **common) == (
        "FAILED", "task_status:FAIL"
    )



def test_validated_model_provider_block_does_not_increment_failure_streak(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-provider-gate", "timeout")
    before = store.task_status("task-provider-gate")
    result = record_loop_outcome(path, {
        "task_id": "task-provider-gate", "status": "BLOCKED", "exit_code": 83,
        "failure_reason": "model_provider_gate:local_adapter_unavailable",
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": "model_provider",
            "reason_code": "local_adapter_unavailable", "exit_code": 83,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    })
    assert result == {"recorded": False, "reason": "preflight_blocked_not_task_failure"}
    assert store.task_status("task-provider-gate") == before


def test_forged_model_provider_block_is_counted_as_failure(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-forged-provider-gate", "status": "BLOCKED", "exit_code": 83,
        "failure_reason": "model_provider_gate:local_adapter_unavailable",
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": "model_provider",
            "reason_code": "local_adapter_unavailable", "exit_code": 83,
            "execution_authorized": True, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    })
    assert outcome["recorded"] is True
    assert outcome["decision"]["action"] in {"REPAIR_ONCE", "HOLD"}
    assert RecoveryStore(path).task_status("task-forged-provider-gate")["consecutive_failures"] == 1



def test_deferred_independent_verification_does_not_mutate_recovery_store(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store.record_failure("task-a", "timeout")
    before = path.read_bytes()
    result = record_loop_outcome(path, {
        "task_id": "task-a", "status": "BLOCKED", "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "base_sha": "a" * 40, "produced_sha": "b" * 40, "run_nonce": "c" * 32,
        "rea_artifact": {"status": "HOLD", "reason_code": "verification_incomplete"},
    }, defer_persistence=True)
    assert result["recorded"] is False
    assert result["status"] == "PENDING_VERIFICATION"
    assert path.read_bytes() == before
    assert store.task_status("task-a")["consecutive_failures"] == 1


def test_deferred_persistence_rejects_non_provisional_result(tmp_path):
    with pytest.raises(ValueError, match="exact provisional REA candidate"):
        record_loop_outcome(tmp_path / "recovery.json", {
            "task_id": "task-a", "status": "FAIL", "exit_code": 1,
            "failure_reason": "task_runtime_failed",
        }, defer_persistence=True)


def test_inferred_allowlisted_failure_code_is_persisted_without_raw_diagnostic(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-inferred-code", "status": "FAIL", "exit_code": 1,
        "failure_reason": "worker validation failed: invalid_change_count",
    })
    assert outcome["decision"]["action"] == "HOLD"
    record = RecoveryStore(path).task_status("task-inferred-code")
    assert record["last_category"] == "invalid_task"
    assert record["last_failure_code"] == "invalid_change_count"
    assert "worker validation failed" not in json.dumps(record)


def test_unallowlisted_failure_code_is_never_persisted(tmp_path):
    path = tmp_path / "recovery.json"
    outcome = record_loop_outcome(path, {
        "task_id": "task-bad-code", "status": "FAIL", "exit_code": 1,
        "failure_reason": "task_runtime_failed", "failure_code": "private raw detail",
    })
    assert outcome["decision"]["action"] == "HOLD"
    record = RecoveryStore(path).task_status("task-bad-code")
    assert record["last_category"] == "invalid_evidence"
    assert record["last_failure_code"] == "invalid_failure_code_evidence"
    assert "private raw detail" not in json.dumps(record)


def test_failure_hold_persists_secret_free_source_run_provenance(tmp_path, monkeypatch):
    path = tmp_path / "recovery.json"
    monkeypatch.setenv("GITHUB_RUN_ID", "50730528542")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv(
        "GITHUB_WORKFLOW_REF",
        "nonkun12/line-bot/.github/workflows/distributed-autonomous-loop.yml@refs/heads/main",
    )

    outcome = record_loop_outcome(path, {
        "task_id": "task-provenance",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "private runtime detail must not be persisted",
        "failure_code": "invalid_change_count",
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
    })

    assert outcome["recorded"] is True
    record = RecoveryStore(path).task_status("task-provenance")
    provenance = record["failure_provenance"]
    assert provenance["source_run_id"] == 50730528542
    assert provenance["source_run_attempt"] == 2
    assert provenance["result_status"] == "FAIL"
    assert provenance["failure_code"] == "invalid_change_count"
    assert provenance["base_sha"] == "a" * 40
    assert provenance["produced_sha"] == "b" * 40
    import hashlib
    assert provenance["failure_reason_sha256"] == hashlib.sha256(
        "private runtime detail must not be persisted".encode("utf-8")
    ).hexdigest()
    assert "private runtime detail" not in json.dumps(record)


@pytest.mark.parametrize("run_id,attempt", [
    (None, "1"),
    ("", "1"),
    ("0", "1"),
    ("not-a-run", "1"),
    ("123", None),
    ("123", ""),
    ("123", "0"),
    ("123", "bad"),
])
def test_missing_or_invalid_actions_identity_skips_failure_provenance(
    tmp_path, monkeypatch, run_id, attempt
):
    if run_id is None:
        monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    else:
        monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    if attempt is None:
        monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    else:
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "owner/repo/.github/workflows/loop.yml@refs/heads/main")

    outcome = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-no-source-provenance",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "runtime failure",
    })

    assert outcome["recorded"] is True
    record = RecoveryStore(tmp_path / "recovery.json").task_status("task-no-source-provenance")
    assert "failure_provenance" not in record


def test_failure_provenance_digest_is_exact_sha256(tmp_path, monkeypatch):
    import hashlib

    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "owner/repo/.github/workflows/loop.yml@refs/heads/main")
    reason = "private diagnostic text"

    outcome = record_loop_outcome(tmp_path / "recovery.json", {
        "task_id": "task-provenance-digest",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": reason,
    })

    assert outcome["recorded"] is True
    provenance = RecoveryStore(tmp_path / "recovery.json").task_status(
        "task-provenance-digest"
    )["failure_provenance"]
    assert provenance["failure_reason_sha256"] == hashlib.sha256(
        reason.encode("utf-8")
    ).hexdigest()
    assert reason not in json.dumps(provenance)


@pytest.mark.parametrize(
    "failure_code,expected_category",
    sorted(__import__("core.loop_failure_codes", fromlist=["FAILURE_CODE_CATEGORIES"]).FAILURE_CODE_CATEGORIES.items()),
)
def test_recovery_adapter_uses_canonical_failure_taxonomy(failure_code, expected_category):
    from scripts.recovery_ai_loop_adapter import _category

    assert _category({
        "status": "FAIL",
        "failure_code": failure_code,
    }) == expected_category
