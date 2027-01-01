"""Safety and recovery regression tests for scripts.recovery_ai."""
import json

import pytest

from scripts.recovery_ai import (
    RecoveryStateError,
    RecoveryStore,
    elapsed_seconds,
    failure_fingerprint,
)


def test_transient_failure_uses_bounded_retry_and_backoff(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    first = store.record_failure("task-a", "network_transient", transient_attempt=1)
    second = store.record_failure("task-a", "network_transient", transient_attempt=2)
    third = store.record_failure("task-a", "network_transient", transient_attempt=3)
    assert (first.action, first.retry_after_seconds) == ("RETRY", 30)
    assert (second.action, second.retry_after_seconds) == ("RETRY", 60)
    assert third.action == "HOLD"
    assert store.task_status("task-a")["held"] is True


def test_same_deterministic_failure_is_not_repaired_repeatedly(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    first = store.record_failure("task-a", "test_regression", ["tests/test_x.py::test_y"])
    second = store.record_failure("task-a", "test_regression", ["tests/test_x.py::test_y"])
    assert first.action == "REPAIR_ONCE"
    assert second.action == "HOLD"
    assert second.reason == "repair_budget_exhausted"


def test_unknown_failure_holds_immediately_without_repair_authorization(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    first = store.record_failure("task-unknown", "unknown")

    assert first.action == "HOLD"
    assert first.requires_human is True
    assert first.reason == "repair_budget_exhausted"
    assert store.task_status("task-unknown")["held"] is True


def test_unknown_failure_streak_holds_after_three_distinct_fingerprints(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    first = store.record_failure("task-unknown", "unknown", ["test.one"])
    second = store.record_failure("task-unknown", "unknown", ["test.two"])
    third = store.record_failure("task-unknown", "unknown", ["test.three"])

    assert first.action == second.action == third.action == "HOLD"
    assert third.consecutive_failures == 3
    assert store.task_status("task-unknown")["held"] is True


def test_three_failures_hold_task_even_if_fingerprints_change(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("task-a", "test_regression", ["test.one"])
    store.record_failure("task-a", "timeout", ["test.two"])
    decision = store.record_failure("task-a", "process_crash", ["test.three"])
    assert decision.action == "HOLD"
    assert decision.consecutive_failures == 3


def test_non_repairable_failure_holds_immediately(tmp_path):
    decision = RecoveryStore(tmp_path / "state.json").record_failure("task-a", "security_violation")
    assert decision.action == "HOLD"
    assert decision.requires_human is True


def test_corrupt_state_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(RecoveryStateError):
        RecoveryStore(path).record_failure("task-a", "timeout")


def test_failure_streak_resets_only_after_verified_success(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("task-a", "timeout")
    with pytest.raises(ValueError):
        store.record_success("task-a", verified=False)
    store.record_success("task-a", verified=True, evidence={
        "task_id": "task-a", "base_sha": "a" * 40,
        "produced_sha": "b" * 40, "run_nonce": "c" * 32,
    })
    status = store.task_status("task-a")
    assert status["consecutive_failures"] == 0
    assert "last_success_at" in status


def test_checkpoint_must_be_verified_and_is_resumable(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    with pytest.raises(ValueError):
        store.save_checkpoint("task-a", "checkpoint-1", verified=False)
    store.save_checkpoint("task-a", "checkpoint-1", verified=True)
    checkpoint = store.resumable_checkpoint()
    assert checkpoint["task_id"] == "task-a"
    assert checkpoint["checkpoint_id"] == "checkpoint-1"
    assert checkpoint["verified"] is True


def test_held_task_requires_explicit_cause_fixed_confirmation(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    for _ in range(3):
        decision = store.record_failure("task-a", "timeout")
    assert decision.action == "HOLD"
    with pytest.raises(ValueError):
        store.resume_held_task("task-a", cause_fixed=False)
    store.resume_held_task("task-a", cause_fixed=True)
    assert store.task_status("task-a")["held"] is False
    assert store.task_status("task-a")["consecutive_failures"] == 0
    assert store.task_status("task-a")["resume_requires_review"] is True


def test_resumed_task_requires_explicit_review_acknowledgement(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    for _ in range(3):
        store.record_failure("task-review", "timeout")
    store.resume_held_task("task-review", cause_fixed=True)
    assert store.task_status("task-review")["resume_requires_review"] is True

    with pytest.raises(ValueError, match="explicit resume review"):
        store.confirm_resume_review("task-review", reviewed=False)

    store.confirm_resume_review("task-review", reviewed=True)
    status = store.task_status("task-review")
    assert status["resume_requires_review"] is False
    assert "resume_reviewed_at" in status


def test_resume_review_cannot_be_confirmed_for_unresumed_or_unflagged_task(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    with pytest.raises(ValueError, match="explicitly resumed"):
        store.confirm_resume_review("task-new", reviewed=True)

    store.record_failure("task-review", "timeout")
    with pytest.raises(ValueError, match="no pending resume review"):
        store.confirm_resume_review("task-review", reviewed=True)


def test_fingerprint_is_stable_and_does_not_include_raw_error_output():
    a = failure_fingerprint("task-a", "test_regression", ["tests/a.py::test_b", "tests/a.py::test_b"])
    b = failure_fingerprint("task-a", "test_regression", ["tests/a.py::test_b"])
    assert a == b
    assert "token" not in a


def test_elapsed_seconds_requires_aware_nonnegative_timestamps():
    assert elapsed_seconds("2026-10-11T00:00:00+00:00", "2026-10-11T00:00:02.345+00:00") == 2.345
    with pytest.raises(ValueError):
        elapsed_seconds("2026-10-11T00:00:00", "2026-10-11T00:00:01+00:00")
    with pytest.raises(ValueError):
        elapsed_seconds("2026-10-11T00:00:02+00:00", "2026-10-11T00:00:01+00:00")


def test_hold_reason_and_last_decision_are_persisted(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    decision = store.record_failure("task-held", "security_violation")
    status = store.task_status("task-held")

    assert decision.action == "HOLD"
    assert status["held"] is True
    assert status["hold_reason"] == "non_repairable_failure"
    assert status["last_decision_action"] == "HOLD"
    assert status["last_decision_reason"] == "non_repairable_failure"


def test_legacy_hold_is_preserved_and_reported_without_inventing_cause(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "checkpoint": None,
        "tasks": {
            "legacy-task": {
                "consecutive_failures": 1,
                "fingerprints": [],
                "held": True,
            }
        },
    }), encoding="utf-8")
    store = RecoveryStore(path)

    decision = store.record_failure("legacy-task", "unknown")
    status = store.task_status("legacy-task")

    assert decision.action == "HOLD"
    assert decision.reason == "previous_hold_requires_explicit_resume"
    assert status["held"] is True
    assert status["hold_reason"] == "legacy_hold_reason_unavailable"
    assert status["last_decision_action"] == "HOLD"


def test_existing_hold_cause_is_not_overwritten_by_later_failure(tmp_path):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store.record_failure("task-held", "security_violation")
    first = store.task_status("task-held")["hold_reason"]

    decision = store.record_failure("task-held", "unknown")
    status = store.task_status("task-held")

    assert decision.reason == "previous_hold_requires_explicit_resume"
    assert status["hold_reason"] == first
    assert status["last_category"] == "unknown"

def test_provider_error_holds_immediately_without_repair_retry(tmp_path):
    decision = RecoveryStore(tmp_path / "state.json").record_failure(
        "task-provider", "provider_error"
    )
    assert decision.action == "HOLD"
    assert decision.reason == "non_repairable_failure"
    assert decision.requires_human is True



def test_recovery_document_timestamp_is_written_and_refreshed(tmp_path):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store.record_failure("task-time", "timeout")
    first = json.loads(path.read_text(encoding="utf-8"))["state_updated_at"]
    assert isinstance(first, str) and first.endswith("+00:00")

    store.record_failure("task-time", "timeout")
    second = json.loads(path.read_text(encoding="utf-8"))["state_updated_at"]
    assert isinstance(second, str) and second.endswith("+00:00")


def test_legacy_recovery_document_gets_timestamp_on_first_write(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "schema_version": 1, "checkpoint": None, "tasks": {}
    }), encoding="utf-8")
    RecoveryStore(path).record_failure("task-legacy", "timeout")
    assert "state_updated_at" in json.loads(path.read_text(encoding="utf-8"))


def test_invalid_existing_recovery_document_timestamp_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "schema_version": 1, "checkpoint": None, "tasks": {},
        "state_updated_at": "not-a-timestamp",
    }), encoding="utf-8")
    with pytest.raises(RecoveryStateError, match="timestamp invalid"):
        RecoveryStore(path).record_failure("task-invalid-time", "timeout")


def test_aggregate_hold_status_reports_clear_then_active(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store._write({"schema_version": 1, "tasks": {}, "checkpoint": None})
    assert store.aggregate_hold_status()["state"] == "CLEAR"

    store.record_failure("task-a", "test_regression", ["test.one"])
    store.record_failure("task-a", "test_regression", ["test.two"])
    store.record_failure("task-a", "test_regression", ["test.three"])

    status = store.aggregate_hold_status()
    assert status["state"] == "ACTIVE"
    assert status["blocked_task_ids"] == ["task-a"]


def test_task_hold_status_ignores_unrelated_held_tasks(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("task-held", "test_regression", ["test.one"])
    store.record_failure("task-held", "test_regression", ["test.two"])
    store.record_failure("task-held", "test_regression", ["test.three"])

    assert store.aggregate_hold_status()["state"] == "ACTIVE"
    assert store.task_hold_status("task-next")["state"] == "CLEAR"
    assert store.task_hold_status("task-held")["state"] == "ACTIVE"


def test_task_hold_status_blocks_same_task_pending_review(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("task-a", "test_regression", ["test.one"])
    store.record_failure("task-a", "test_regression", ["test.two"])
    store.record_failure("task-a", "test_regression", ["test.three"])
    store.resume_held_task("task-a", cause_fixed=True)

    assert store.task_hold_status("task-a")["state"] == "ACTIVE"
    assert store.task_hold_status("task-b")["state"] == "CLEAR"



@pytest.mark.parametrize(
    "record",
    [
        None,
        [],
        {"consecutive_failures": 1},
        {"held": "false"},
        {"held": False, "resume_requires_review": "false"},
    ],
)
def test_task_hold_status_rejects_malformed_records_fail_closed(tmp_path, record):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": record},
        "checkpoint": None,
    })

    with pytest.raises(RecoveryStateError):
        store.task_hold_status("task-a")


def test_task_hold_status_rejects_malformed_unrelated_record(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store._write({
        "schema_version": 1,
        "tasks": {
            "task-current": {"held": False},
            "task-corrupt": None,
        },
        "checkpoint": None,
    })

    with pytest.raises(RecoveryStateError, match="record invalid"):
        store.task_hold_status("task-current")


def test_task_hold_status_rejects_missing_freshness_marker(tmp_path):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({"schema_version": 1, "tasks": {}, "checkpoint": None})
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("state_updated_at")
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(RecoveryStateError, match="freshness marker missing"):
        store.task_hold_status("task-a")


def test_task_hold_status_preserves_global_security_violation_brake(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store._write({
        "schema_version": 1,
        "tasks": {
            "task-security": {
                "held": True,
                "resume_requires_review": False,
                "hold_category": "security_violation",
            },
            "task-current": {
                "held": False,
                "resume_requires_review": False,
            },
        },
        "checkpoint": None,
    })

    status = store.task_hold_status("task-current")
    assert status["state"] == "ACTIVE"
    assert status["blocked_task_ids"] == ["task-security"]


def test_record_success_does_not_overwrite_null_task_record(tmp_path):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": None},
        "checkpoint": None,
    })
    before = path.read_text(encoding="utf-8")
    evidence = {
        "task_id": "task-a",
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "run_nonce": "c" * 32,
    }

    with pytest.raises(RecoveryStateError, match="record invalid"):
        store.record_success("task-a", verified=True, evidence=evidence)
    assert path.read_text(encoding="utf-8") == before


def test_aggregate_hold_status_blocks_resume_pending_review(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("task-a", "test_regression", ["test.one"])
    store.record_failure("task-a", "test_regression", ["test.two"])
    store.record_failure("task-a", "test_regression", ["test.three"])
    store.resume_held_task("task-a", cause_fixed=True)

    status = store.aggregate_hold_status()
    assert status["state"] == "ACTIVE"
    assert status["blocked_task_ids"] == ["task-a"]


def test_aggregate_hold_status_rejects_ambiguous_task_record(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": {"consecutive_failures": 1}},
        "checkpoint": None,
        "state_updated_at": "2026-11-17T00:00:00+00:00",
    })

    with pytest.raises(RecoveryStateError, match="hold state ambiguous"):
        store.aggregate_hold_status()



def test_aggregate_hold_status_rejects_missing_freshness_marker(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store._write({"schema_version": 1, "tasks": {}, "checkpoint": None})
    data = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    data.pop("state_updated_at")
    (tmp_path / "state.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(RecoveryStateError, match="freshness marker missing"):
        store.aggregate_hold_status()



def test_ensure_initialized_creates_timestamped_canonical_state(tmp_path):
    path = tmp_path / "nested" / "recovery.json"
    store = RecoveryStore(path)

    store.ensure_initialized()

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["tasks"] == {}
    assert data["checkpoint"] is None
    assert data["state_updated_at"]


def test_ensure_initialized_never_overwrites_existing_state(tmp_path):
    path = tmp_path / "recovery.json"
    store = RecoveryStore(path)
    store._write({"schema_version": 1, "tasks": {"task-a": {"held": True}}, "checkpoint": None})
    before = path.read_text(encoding="utf-8")

    store.ensure_initialized()

    assert path.read_text(encoding="utf-8") == before


def test_ensure_initialized_rejects_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text('{"schema_version": 1, "tasks": {}, "checkpoint": null}', encoding="utf-8")
    link = tmp_path / "recovery.json"
    link.symlink_to(target)
    store = RecoveryStore(link)

    with pytest.raises(RecoveryStateError, match="not a regular file"):
        store.ensure_initialized()


@pytest.mark.parametrize("held_value", ["true", 1, None])
def test_record_failure_rejects_ambiguous_persisted_hold_without_mutation(tmp_path, held_value):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": {"held": held_value, "consecutive_failures": 0, "fingerprints": []}},
        "checkpoint": None,
    })
    before = path.read_text(encoding="utf-8")

    with pytest.raises(RecoveryStateError, match="hold state ambiguous"):
        store.record_failure("task-a", "timeout")

    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("held_value", ["true", 1, None])
def test_record_success_rejects_ambiguous_persisted_hold_without_mutation(tmp_path, held_value):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": {"held": held_value, "consecutive_failures": 1, "same_fingerprint_attempts": 1}},
        "checkpoint": None,
    })
    before = path.read_text(encoding="utf-8")
    evidence = {
        "task_id": "task-a", "base_sha": "a" * 40,
        "produced_sha": "b" * 40, "run_nonce": "c" * 32,
    }

    with pytest.raises(RecoveryStateError, match="hold state ambiguous"):
        store.record_success("task-a", verified=True, evidence=evidence)

    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("counter_value", ["0", True, -1])
def test_record_failure_rejects_corrupt_failure_counter_without_mutation(tmp_path, counter_value):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-a": {"held": False, "consecutive_failures": counter_value, "fingerprints": []}},
        "checkpoint": None,
    })
    before = path.read_text(encoding="utf-8")

    with pytest.raises(RecoveryStateError, match="consecutive failure count invalid"):
        store.record_failure("task-a", "timeout")

    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("attempt", [0, -1, True, 1.5])
def test_record_failure_rejects_invalid_transient_attempt(attempt):
    with pytest.raises(ValueError, match="transient_attempt must be a positive integer"):
        RecoveryStore.__new__(RecoveryStore).record_failure("task-a", "network_transient", transient_attempt=attempt)

@pytest.mark.parametrize(
    "record",
    [
        {},
        {"held": False},
        {"held": False, "consecutive_failures": 0},
        {"held": "false", "consecutive_failures": 0, "fingerprints": []},
        {"held": False, "consecutive_failures": 0, "fingerprints": ["not-a-sha256"]},
    ],
)
def test_record_failure_rejects_incomplete_existing_record_without_repair(tmp_path, record):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    original = {
        "schema_version": 1,
        "tasks": {"task-a": record},
        "checkpoint": None,
    }
    store._write(original)
    before = json.loads(path.read_text(encoding="utf-8"))

    with pytest.raises(RecoveryStateError):
        store.record_failure("task-a", "test_regression", ["tests/test_x.py::test_y"])

    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["tasks"]["task-a"] == before["tasks"]["task-a"]



@pytest.mark.parametrize(
    "record",
    [
        None,
        [],
        {},
        {"held": "false"},
        {"held": 0},
    ],
)
def test_independent_verification_rejects_corrupt_existing_record_without_mutation(tmp_path, record):
    path = tmp_path / "state.json"
    store = RecoveryStore(path)
    store._write({
        "schema_version": 1,
        "tasks": {"task-rea": record},
        "checkpoint": None,
    })
    before = path.read_text(encoding="utf-8")
    evidence = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": "a" * 40,
        "candidate_branch": "rea-candidate/123",
        "verification_run_id": 123,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }

    with pytest.raises(RecoveryStateError):
        store.record_independent_verification_pending_review("task-rea", evidence=evidence)

    assert path.read_text(encoding="utf-8") == before


def test_r01_injected_timeout_persists_one_shot_repair_then_holds_duplicate(tmp_path):
    path = tmp_path / "r01-recovery-state.json"
    task_id = "r01-isolated-timeout"
    failing_tests = ["tests/test_r01_fixture.py::test_injected_timeout"]

    first = RecoveryStore(path).record_failure(task_id, "timeout", failing_tests)
    assert first.action == "REPAIR_ONCE"
    assert first.requires_human is False

    reloaded = RecoveryStore(path)
    status = reloaded.task_status(task_id)
    assert status["consecutive_failures"] == 1
    assert status["last_category"] == "timeout"
    assert status["same_fingerprint_attempts"] == 1
    assert status["last_decision_action"] == "REPAIR_ONCE"
    assert status["held"] is False

    second = reloaded.record_failure(task_id, "timeout", failing_tests)
    assert second.action == "HOLD"
    assert second.reason == "repair_budget_exhausted"

    final = RecoveryStore(path).task_status(task_id)
    assert final["held"] is True
    assert final["same_fingerprint_attempts"] == 2
    assert final["last_decision_action"] == "HOLD"


_VALID_FAILURE_PROVENANCE = {
    "source_run_id": 123,
    "source_run_attempt": 1,
    "source_workflow_ref": "owner/repo/.github/workflows/loop.yml@refs/heads/main",
    "result_status": "FAIL",
    "exit_code": 1,
    "failure_code": "invalid_change_count",
    "failure_reason_sha256": "a" * 64,
    "base_sha": "b" * 40,
    "produced_sha": "c" * 40,
}


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(extra="not-allowed"),
    lambda p: p.update(source_run_id=0),
    lambda p: p.update(source_run_id=-1),
    lambda p: p.update(source_run_id=True),
    lambda p: p.update(source_run_attempt="2"),
    lambda p: p.update(source_workflow_ref="bad ref"),
    lambda p: p.update(result_status="SUCCESS"),
    lambda p: p.update(result_status=["FAIL"]),
    lambda p: p.update(exit_code=0),
    lambda p: p.update(exit_code=True),
    lambda p: p.update(failure_code="private raw detail"),
    lambda p: p.update(failure_reason_sha256="d" * 63),
    lambda p: p.update(base_sha="A" * 40),
    lambda p: p.update(produced_sha="e" * 39),
])
def test_recovery_store_rejects_invalid_failure_provenance(tmp_path, mutate):
    provenance = dict(_VALID_FAILURE_PROVENANCE)
    mutate(provenance)
    store = RecoveryStore(tmp_path / "state.json")
    with pytest.raises(ValueError, match="failure provenance"):
        store.record_failure(
            "task-invalid-provenance", "timeout",
            failure_provenance=provenance,
        )
    assert not (tmp_path / "state.json").exists()


def test_recovery_store_preserves_existing_hold_when_recording_provenance(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    initial = store.record_failure("task-held-provenance", "invalid_task")
    assert initial.action == "HOLD"
    assert store.task_status("task-held-provenance")["held"] is True

    subsequent = store.record_failure(
        "task-held-provenance", "timeout",
        failure_provenance=dict(_VALID_FAILURE_PROVENANCE),
    )
    record = store.task_status("task-held-provenance")
    assert subsequent.action == "HOLD"
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert record["failure_provenance"]["source_run_id"] == 123


def test_recovery_store_drops_stale_provenance_when_latest_failure_has_no_source(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure(
        "task-provenance-stale", "timeout",
        failure_provenance=dict(_VALID_FAILURE_PROVENANCE),
    )
    store.record_failure("task-provenance-stale", "timeout")
    record = store.task_status("task-provenance-stale")
    assert "failure_provenance" not in record


def test_recovery_store_replaces_provenance_with_latest_failure_source(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    first = dict(_VALID_FAILURE_PROVENANCE)
    second = dict(_VALID_FAILURE_PROVENANCE, source_run_id=456, source_run_attempt=3)
    store.record_failure("task-provenance-refresh", "timeout", failure_provenance=first)
    store.record_failure("task-provenance-refresh", "timeout", failure_provenance=second)
    record = store.task_status("task-provenance-refresh")
    assert record["failure_provenance"]["source_run_id"] == 456
    assert record["failure_provenance"]["source_run_attempt"] == 3



def test_utc_now_returns_iso8601_timestamp_with_utc_offset():
    from datetime import datetime, timedelta

    from scripts.recovery_ai import utc_now

    timestamp = utc_now()
    parsed = datetime.fromisoformat(timestamp)

    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)
    assert timestamp.endswith("+00:00")


def test_three_worker_rea_evidence_is_task_bound_and_remains_held(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    evidence = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": "a" * 40,
        "candidate_branch": "rea-candidate/123/task-rea",
        "verification_run_id": 456,
        "base_sha": "b" * 40,
        "lease_id": "c" * 64,
        "run_nonce": "d" * 32,
        "patch_sha256": "e" * 64,
        "worker_produced_sha": "f" * 40,
        "test_outcome": "SUCCESS",
        "identity_outcome": "SUCCESS",
        "risk": "LOW",
        "rea_diff_sha256": "1" * 64,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }

    result = store.record_independent_verification_pending_review("task-rea", evidence=evidence)
    status = store.task_status("task-rea")

    assert result["candidate_sha"] == "a" * 40
    assert result["base_sha"] == "b" * 40
    assert result["lease_id"] == "c" * 64
    assert result["run_nonce"] == "d" * 32
    assert status["held"] is True
    assert status["review_state"] == "HUMAN_REVIEW_REQUIRED"
    assert result["execution_authorized"] is False
    assert result["recovery_ai_resume_authorized"] is False


def test_three_worker_rea_rejects_unbound_or_nonpassing_receipt(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    evidence = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": "a" * 40,
        "candidate_branch": "rea-candidate/123/task-rea",
        "verification_run_id": 456,
        "base_sha": "b" * 40,
        "lease_id": "c" * 64,
        "run_nonce": "d" * 32,
        "patch_sha256": "e" * 64,
        "worker_produced_sha": "f" * 40,
        "test_outcome": "SUCCESS",
        "identity_outcome": "SUCCESS",
        "risk": "HIGH",
        "rea_diff_sha256": "1" * 64,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    with pytest.raises(ValueError, match="independent verification evidence is invalid"):
        store.record_independent_verification_pending_review("task-rea", evidence=evidence)

@pytest.mark.parametrize(
    "category",
    ["network_transient", "service_unavailable", "rate_limited"],
)
def test_every_transient_category_uses_the_same_bounded_retry_budget(tmp_path, category):
    store = RecoveryStore(tmp_path / "state.json")

    first = store.record_failure(f"task-{category}", category, transient_attempt=1)
    second = store.record_failure(f"task-{category}", category, transient_attempt=2)
    third = store.record_failure(f"task-{category}", category, transient_attempt=3)

    assert (first.action, first.retry_after_seconds) == ("RETRY", 30)
    assert (second.action, second.retry_after_seconds) == ("RETRY", 60)
    assert third.action == "HOLD"
    assert third.requires_human is True
    assert store.task_status(f"task-{category}")["held"] is True


@pytest.mark.parametrize(
    "category",
    ["invalid_task", "invalid_evidence", "security_violation", "provider_error"],
)
def test_non_repairable_categories_never_receive_retry_or_repair(category, tmp_path):
    decision = RecoveryStore(tmp_path / "state.json").record_failure(
        f"task-{category}", category, transient_attempt=1
    )

    assert decision.action == "HOLD"
    assert decision.retry_after_seconds == 0
    assert decision.requires_human is True
    assert decision.reason == "non_repairable_failure"
    assert RecoveryStore(tmp_path / "state.json").task_status(f"task-{category}")["held"] is True


def _r1_owner_hold_clear_approval():
    return {
        "repository": "nonkun12/line-bot",
        "issue_number": 2615,
        "comment_id": 8233742553,
        "author_login": "nonkun12",
        "author_association": "OWNER",
        "body": (
            "HOLD解除承認: agent-events-empty-payload-immutable-20261230-r1 のHOLD解除と、"
            "r2タスク1件の単独LOOP実行を承認します（2026-12-31）"
        ),
        "created_at": "2026-12-30T20:30:02Z",
    }


def test_approved_r1_hold_clear_only_preserves_failure_history_and_scopes_global_exception(tmp_path):
    store = RecoveryStore(tmp_path / "state.json", approval_verifier=lambda approval: True)
    r1 = "agent-events-empty-payload-immutable-20261230-r1"
    store.record_failure(r1, "security_violation")
    before = store.task_status(r1)
    store.record_failure("unrelated-security-task", "security_violation")
    unrelated_before = store.task_status("unrelated-security-task")

    store.clear_approved_r1_hold_only(r1, approval_record=_r1_owner_hold_clear_approval())

    after = store.task_status(r1)
    assert after["held"] is False
    assert after["consecutive_failures"] == before["consecutive_failures"] == 1
    assert after["same_fingerprint_attempts"] == before["same_fingerprint_attempts"] == 1
    assert after["fingerprints"] == before["fingerprints"]
    assert after["hold_category"] == before["hold_category"] == "security_violation"
    assert after["last_category"] == before["last_category"] == "security_violation"
    assert after["hold_clear_approval"]["comment_id"] == 8233742553
    assert store.task_status("unrelated-security-task") == unrelated_before
    assert store.aggregate_hold_status()["blocked_task_ids"] == ["unrelated-security-task"]
    assert store.task_hold_status("agent-events-empty-payload-immutable-20261230-r2")["blocked_task_ids"] == [
        "unrelated-security-task"
    ]



def test_r1_exception_fails_closed_when_live_approval_cannot_be_reverified(tmp_path):
    verified = True
    store = RecoveryStore(tmp_path / "state.json", approval_verifier=lambda approval: verified)
    r1 = "agent-events-empty-payload-immutable-20261230-r1"
    store.record_failure(r1, "security_violation")
    store.clear_approved_r1_hold_only(r1, approval_record=_r1_owner_hold_clear_approval())
    record = store.task_status(r1)
    assert record["held"] is False
    assert store.aggregate_hold_status()["blocked_task_ids"] == []

    # A later API denial/outage must revoke the exception at the next HOLD decision.
    store._approval_verifier = lambda approval: False
    assert store.aggregate_hold_status()["blocked_task_ids"] == [r1]
    assert store.task_hold_status("agent-events-empty-payload-immutable-20261230-r2")["blocked_task_ids"] == [r1]


def test_r1_clear_rejects_live_approval_verification_failure(tmp_path):
    store = RecoveryStore(tmp_path / "state.json", approval_verifier=lambda approval: False)
    r1 = "agent-events-empty-payload-immutable-20261230-r1"
    store.record_failure(r1, "security_violation")
    with pytest.raises(ValueError, match="live GitHub OWNER approval verification failed"):
        store.clear_approved_r1_hold_only(r1, approval_record=_r1_owner_hold_clear_approval())
    assert store.task_status(r1)["held"] is True

def test_approved_r1_hold_clear_rejects_any_other_task_id(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("another-task", "security_violation")
    with pytest.raises(ValueError, match="exact r1 task ID"):
        store.clear_approved_r1_hold_only(
            "another-task", approval_record=_r1_owner_hold_clear_approval()
        )
    assert store.task_status("another-task")["held"] is True


@pytest.mark.parametrize("field,value", [
    ("comment_id", 8233742554),
    ("author_login", "someone-else"),
    ("author_association", "COLLABORATOR"),
    ("body", "HOLD解除承認: different task"),
    ("issue_number", 2616),
])
def test_approved_r1_hold_clear_rejects_unmatched_owner_receipt(tmp_path, field, value):
    store = RecoveryStore(tmp_path / "state.json")
    r1 = "agent-events-empty-payload-immutable-20261230-r1"
    store.record_failure(r1, "security_violation")
    approval = _r1_owner_hold_clear_approval()
    approval[field] = value
    with pytest.raises(ValueError, match="OWNER approval record"):
        store.clear_approved_r1_hold_only(r1, approval_record=approval)
    assert store.task_status(r1)["held"] is True


def test_unapproved_security_violation_remains_a_global_hold(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    store.record_failure("unrelated-security-task", "security_violation")
    status = store.aggregate_hold_status()
    assert status["state"] == "ACTIVE"
    assert status["blocked_task_ids"] == ["unrelated-security-task"]


def test_record_success_rejects_corrupt_persisted_counters_without_mutation(tmp_path):
    evidence = {
        "task_id": "task-success-counter",
        "base_sha": "a" * 40,
        "produced_sha": "b" * 40,
        "run_nonce": "c" * 32,
    }

    for counter in ("consecutive_failures", "same_fingerprint_attempts"):
        for invalid_value in ("0", True, -1):
            path = tmp_path / f"{counter}-{str(invalid_value).lower()}.json"
            store = RecoveryStore(path)
            record = {
                "held": False,
                "consecutive_failures": 1,
                "same_fingerprint_attempts": 1,
            }
            record[counter] = invalid_value
            store._write({
                "schema_version": 1,
                "tasks": {"task-success-counter": record},
                "checkpoint": None,
            })
            before = path.read_text(encoding="utf-8")

            with pytest.raises(RecoveryStateError, match=f"{counter.replace('_', ' ')} invalid"):
                store.record_success("task-success-counter", verified=True, evidence=evidence)

            assert path.read_text(encoding="utf-8") == before


def test_independent_verification_preserves_existing_recovery_hold(tmp_path):
    store = RecoveryStore(tmp_path / "state.json")
    task_id = "task-rea-existing-hold"
    decision = store.record_failure(task_id, "security_violation")
    assert decision.action == "HOLD"
    before = dict(store._read()["tasks"][task_id])

    evidence = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": "a" * 40,
        "candidate_branch": "rea-candidate/789",
        "verification_run_id": 789,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }

    result = store.record_independent_verification_pending_review(task_id, evidence=evidence)
    after = store._read()["tasks"][task_id]

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert after["independent_verification"] == result
    assert after["review_state"] == "HUMAN_REVIEW_REQUIRED"
    assert after["held"] is True
    assert after["hold_reason"] == before["hold_reason"]
    assert after["hold_category"] == before["hold_category"]
    assert after["last_decision_action"] == before["last_decision_action"] == "HOLD"
    assert after["last_decision_reason"] == before["last_decision_reason"]
    assert after["consecutive_failures"] == before["consecutive_failures"]
    assert after["same_fingerprint_attempts"] == before["same_fingerprint_attempts"]
