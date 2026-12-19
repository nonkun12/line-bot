import pytest

from scripts.recovery_ai import RecoveryStateError, RecoveryStore
from scripts.recovery_ai_supervisor_evidence import build_recovery_decision_evidence


TASK = "task-a"
BASE = "a" * 40
PRODUCED = "b" * 40
NONCE = "c" * 32


def identity(**overrides):
    values = {
        "task_id": TASK,
        "logical_task_id": "logical-a",
        "lease_id": "d" * 64,
        "owner": "github-actions:supervisor",
        "run_nonce": NONCE,
        "source_sha": BASE,
    }
    values.update(overrides)
    return values


def verified_store(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    store.record_success(TASK, verified=True, evidence={
        "task_id": TASK,
        "base_sha": BASE,
        "produced_sha": PRODUCED,
        "run_nonce": NONCE,
    })
    return store


def test_emits_allow_completion_only_from_exact_verified_success(tmp_path):
    evidence = build_recovery_decision_evidence(verified_store(tmp_path), **identity())

    assert evidence["decision"] == "ALLOW_COMPLETION"
    assert evidence["status"] == "CLEAR"
    assert evidence["held"] is False
    assert evidence["resume_requires_review"] is False
    assert evidence["success_evidence"]["produced_sha"] == PRODUCED
    assert evidence["lease_id"] == "d" * 64
    assert evidence["run_nonce"] == NONCE


@pytest.mark.parametrize("overrides", [
    {"source_sha": "e" * 40},
    {"run_nonce": "f" * 32},
])
def test_rejects_success_from_different_source_or_nonce(tmp_path, overrides):
    with pytest.raises(RecoveryStateError, match="success_identity_mismatch"):
        build_recovery_decision_evidence(verified_store(tmp_path), **identity(**overrides))


def test_rejects_missing_verified_success(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    # Create a well-formed, non-held task record without any success receipt.
    store.record_failure(TASK, "timeout")
    with pytest.raises(RecoveryStateError, match="verified_success_missing"):
        build_recovery_decision_evidence(store, **identity())


def test_rejects_active_hold(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    store.record_failure(TASK, "security_violation")
    with pytest.raises(RecoveryStateError, match="hold_active"):
        build_recovery_decision_evidence(store, **identity())


def test_rejects_pending_post_resume_review(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    store.record_failure(TASK, "security_violation")
    store.resume_held_task(TASK, cause_fixed=True)
    store.confirm_resume_review(TASK, reviewed=True)
    store.request_resume_review_for_goal_hold(TASK, cause_fixed=True)
    store.record_success(TASK, verified=True, evidence={
        "task_id": TASK, "base_sha": BASE, "produced_sha": PRODUCED, "run_nonce": NONCE,
    })
    with pytest.raises(RecoveryStateError, match="hold_active|review_pending"):
        build_recovery_decision_evidence(store, **identity())


@pytest.mark.parametrize("overrides", [
    {"lease_id": ""},
    {"logical_task_id": ""},
    {"owner": ""},
    {"source_sha": "not-a-sha"},
    {"run_nonce": "not-a-nonce"},
])
def test_rejects_invalid_supervisor_identity(tmp_path, overrides):
    with pytest.raises(RecoveryStateError):
        build_recovery_decision_evidence(verified_store(tmp_path), **identity(**overrides))


def test_global_security_hold_blocks_otherwise_verified_task(tmp_path):
    store = verified_store(tmp_path)
    store.record_failure("unrelated-task", "security_violation")
    with pytest.raises(RecoveryStateError, match="hold_active"):
        build_recovery_decision_evidence(store, **identity())


def test_supervisor_snapshot_rejects_missing_freshness_marker(tmp_path):
    store = verified_store(tmp_path)
    data = store._read()
    data.pop("state_updated_at")
    store.path.write_text(__import__("json").dumps(data), encoding="utf-8")
    with pytest.raises(RecoveryStateError, match="freshness marker"):
        build_recovery_decision_evidence(store, **identity())
