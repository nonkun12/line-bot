import json

import pytest

from scripts.confirm_recovery_resume_review import confirm_in_durable_state
from scripts.recovery_ai import RecoveryStore, RecoveryStateError


REVIEW_EVIDENCE = {
    "repair_sha": "c1a5a83cf631e2d2065342fbb1815cfbf910507d",
    "failure_run_id": 48227906614,
    "pytest_run_id": 48249557525,
    "rea_run_id": 48249891484,
}


def _state_with_pending_review(path):
    recovery_path = path.parent / "recovery-source.json"
    store = RecoveryStore(recovery_path)
    for _ in range(3):
        store.record_failure("task-a", "timeout")
    store.resume_held_task("task-a", cause_fixed=True)
    state = {
        "version": 1,
        "completed": [],
        "recovery_ai": json.loads(recovery_path.read_text(encoding="utf-8")),
        "recovery_rag": [],
    }
    path.write_text(json.dumps(state), encoding="utf-8")


def test_confirm_review_updates_durable_state_and_preserves_other_fields(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    confirm_in_durable_state(state_path, "task-a", **REVIEW_EVIDENCE)

    durable = json.loads(state_path.read_text(encoding="utf-8"))
    record = durable["recovery_ai"]["tasks"]["task-a"]
    assert record["held"] is False
    assert record["resume_requires_review"] is False
    assert record["resume_reviewed_at"]
    assert record["resume_reviewed_evidence_status"] == "VERIFIED"
    assert record["resume_reviewed_repair_sha"] == REVIEW_EVIDENCE["repair_sha"]
    assert record["resume_reviewed_failure_run_id"] == REVIEW_EVIDENCE["failure_run_id"]
    assert record["resume_reviewed_pytest_run_id"] == REVIEW_EVIDENCE["pytest_run_id"]
    assert record["resume_reviewed_rea_run_id"] == REVIEW_EVIDENCE["rea_run_id"]
    assert durable["completed"] == []
    assert durable["recovery_rag"] == []


def test_confirm_review_updates_local_recovery_state_with_durable_state(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    recovery_path = tmp_path / "recovery-ai-state.json"
    recovery_path.write_text(
        json.dumps(json.loads(state_path.read_text(encoding="utf-8"))["recovery_ai"]),
        encoding="utf-8",
    )

    confirm_in_durable_state(state_path, "task-a", recovery_path, **REVIEW_EVIDENCE)

    durable = json.loads(state_path.read_text(encoding="utf-8"))["recovery_ai"]
    local = json.loads(recovery_path.read_text(encoding="utf-8"))
    assert local == durable
    assert local["tasks"]["task-a"]["resume_requires_review"] is False


def test_confirm_review_rejects_mismatched_local_recovery_state(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    recovery_path = tmp_path / "recovery-ai-state.json"
    recovery_path.write_text(json.dumps({"schema_version": 1, "tasks": {}, "checkpoint": {}}))

    before = state_path.read_bytes()
    with pytest.raises(RecoveryStateError, match="state mismatch"):
        confirm_in_durable_state(state_path, "task-a", recovery_path, **REVIEW_EVIDENCE)

    assert state_path.read_bytes() == before


def test_confirm_review_rejects_unknown_task_without_mutating_state(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    before = state_path.read_bytes()

    with pytest.raises(ValueError, match="explicitly resumed"):
        confirm_in_durable_state(state_path, "missing-task", **REVIEW_EVIDENCE)

    assert state_path.read_bytes() == before


def test_confirm_review_rejects_corrupt_durable_state(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    state_path.write_text("{broken", encoding="utf-8")
    before = state_path.read_bytes()

    with pytest.raises(RecoveryStateError, match="unreadable"):
        confirm_in_durable_state(state_path, "task-a", **REVIEW_EVIDENCE)

    assert state_path.read_bytes() == before


def test_main_blocks_corrupt_durable_state_without_mutating_file(
    tmp_path, monkeypatch, capsys
):
    state_path = tmp_path / ".autonomous-loop-state.json"
    state_path.write_text("{broken", encoding="utf-8")
    before = state_path.read_bytes()

    module_globals = confirm_in_durable_state.__globals__
    namespace = module_globals["argparse"].Namespace(
        state_file=str(state_path),
        task_id="task-a",
        recovery_state_file=None,
        repair_sha=REVIEW_EVIDENCE["repair_sha"],
        failure_run_id=REVIEW_EVIDENCE["failure_run_id"],
        pytest_run_id=REVIEW_EVIDENCE["pytest_run_id"],
        rea_run_id=REVIEW_EVIDENCE["rea_run_id"],
    )
    monkeypatch.setattr(
        module_globals["argparse"].ArgumentParser,
        "parse_args",
        lambda _self: namespace,
    )

    result = module_globals["main"]()
    captured = capsys.readouterr()

    assert result == 1
    assert captured.out.strip() == "Recovery AI resume review blocked: RecoveryStateError"
    assert state_path.read_bytes() == before


def test_main_blocks_unknown_task_with_value_error_without_mutating_file(
    tmp_path, monkeypatch, capsys
):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    before = state_path.read_bytes()

    module_globals = confirm_in_durable_state.__globals__
    namespace = module_globals["argparse"].Namespace(
        state_file=str(state_path),
        task_id="missing-task",
        recovery_state_file=None,
        repair_sha=REVIEW_EVIDENCE["repair_sha"],
        failure_run_id=REVIEW_EVIDENCE["failure_run_id"],
        pytest_run_id=REVIEW_EVIDENCE["pytest_run_id"],
        rea_run_id=REVIEW_EVIDENCE["rea_run_id"],
    )
    monkeypatch.setattr(
        module_globals["argparse"].ArgumentParser,
        "parse_args",
        lambda _self: namespace,
    )

    result = module_globals["main"]()
    captured = capsys.readouterr()

    assert result == 1
    assert captured.out.strip() == "Recovery AI resume review blocked: ValueError"
    assert state_path.read_bytes() == before

def test_main_passes_cli_paths_and_task_id_to_confirmation(
    tmp_path, monkeypatch
) -> None:
    import sys

    from scripts import confirm_recovery_resume_review

    state_file = tmp_path / "durable-state.json"
    task_id = "task-cli-review"
    called = {}

    def capture_confirmation(state_path, received_task_id, recovery_state_path=None, catalog_path=None, **evidence):
        called["state_path"] = state_path
        called["task_id"] = received_task_id
        called["recovery_state_path"] = recovery_state_path
        called["catalog_path"] = catalog_path
        called["evidence"] = evidence

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "confirm_recovery_resume_review",
            "--state-file", str(state_file),
            "--task-id", task_id,
            "--repair-sha", REVIEW_EVIDENCE["repair_sha"],
            "--failure-run-id", str(REVIEW_EVIDENCE["failure_run_id"]),
            "--pytest-run-id", str(REVIEW_EVIDENCE["pytest_run_id"]),
            "--rea-run-id", str(REVIEW_EVIDENCE["rea_run_id"]),
        ],
    )
    monkeypatch.setattr(
        confirm_recovery_resume_review,
        "confirm_in_durable_state",
        capture_confirmation,
    )

    assert confirm_recovery_resume_review.main() == 0
    assert called["state_path"] == str(state_file)
    assert called["task_id"] == task_id
    assert called["evidence"] == REVIEW_EVIDENCE


def test_confirm_review_releases_only_exact_approved_goal_task_to_pending(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    task_id = "task-a"
    state["goal_autopilot"] = {"goal_id": "distributed-loop-main-goal-v1", "tasks": [
        {"task_id": task_id, "status": "HELD", "execution_authorized": True,
         "instruction": "approved instruction", "allowed_paths": ["tests/test_example.py"]},
        {"task_id": "other-task", "status": "HELD", "execution_authorized": True},
    ]}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tasks": [{"id": task_id, "execution_approved": True,
        "instruction": "approved instruction", "allowed_paths": ["tests/test_example.py"]}]}), encoding="utf-8")

    confirm_in_durable_state(state_path, task_id, catalog_path=catalog_path, **REVIEW_EVIDENCE)

    durable = json.loads(state_path.read_text(encoding="utf-8"))
    records = durable["goal_autopilot"]["tasks"]
    assert records[0]["status"] == "PENDING"
    assert records[1]["status"] == "HELD"
    assert durable["recovery_ai"]["tasks"][task_id]["resume_requires_review"] is False


def test_confirm_review_keeps_goal_held_when_catalog_definition_mismatches(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    task_id = "task-a"
    state["goal_autopilot"] = {"goal_id": "distributed-loop-main-goal-v1", "tasks": [
        {"task_id": task_id, "status": "HELD", "execution_authorized": True,
         "instruction": "different instruction", "allowed_paths": ["tests/test_example.py"]},
    ]}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tasks": [{"id": task_id, "execution_approved": True,
        "instruction": "approved instruction", "allowed_paths": ["tests/test_example.py"]}]}), encoding="utf-8")
    before = state_path.read_bytes()

    with pytest.raises(RecoveryStateError, match="not exactly approved"):
        confirm_in_durable_state(state_path, task_id, catalog_path=catalog_path, **REVIEW_EVIDENCE)

    assert state_path.read_bytes() == before


def test_confirm_review_preserves_exact_approved_goal_task_already_pending(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    task_id = "task-a"
    state["goal_autopilot"] = {"goal_id": "distributed-loop-main-goal-v1", "tasks": [
        {"task_id": task_id, "status": "PENDING", "execution_authorized": True,
         "instruction": "approved instruction", "allowed_paths": ["tests/test_example.py"]},
        {"task_id": "other-task", "status": "HELD", "execution_authorized": True},
    ]}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps({"tasks": [{"id": task_id, "execution_approved": True,
        "instruction": "approved instruction", "allowed_paths": ["tests/test_example.py"]}]}), encoding="utf-8")

    confirm_in_durable_state(state_path, task_id, catalog_path=catalog_path, **REVIEW_EVIDENCE)

    durable = json.loads(state_path.read_text(encoding="utf-8"))
    records = durable["goal_autopilot"]["tasks"]
    assert records[0]["status"] == "PENDING"
    assert records[1]["status"] == "HELD"
    assert durable["recovery_ai"]["tasks"][task_id]["held"] is False
    assert durable["recovery_ai"]["tasks"][task_id]["resume_requires_review"] is False


def test_confirm_review_backfills_evidence_for_already_reviewed_record(tmp_path):
    state_path = tmp_path / ".autonomous-loop-state.json"
    _state_with_pending_review(state_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    record = state["recovery_ai"]["tasks"]["task-a"]
    record["resume_requires_review"] = False
    record["resume_reviewed_at"] = "2026-12-09T11:27:53.289242+00:00"
    state_path.write_text(json.dumps(state), encoding="utf-8")

    confirm_in_durable_state(state_path, "task-a", **REVIEW_EVIDENCE)

    durable = json.loads(state_path.read_text(encoding="utf-8"))
    reviewed = durable["recovery_ai"]["tasks"]["task-a"]
    assert reviewed["resume_requires_review"] is False
    assert reviewed["resume_reviewed_at"] == "2026-12-09T11:27:53.289242+00:00"
    assert reviewed["resume_reviewed_evidence_status"] == "VERIFIED"
    assert reviewed["resume_reviewed_repair_sha"] == REVIEW_EVIDENCE["repair_sha"]
    assert reviewed["resume_reviewed_failure_run_id"] == REVIEW_EVIDENCE["failure_run_id"]
    assert reviewed["resume_reviewed_pytest_run_id"] == REVIEW_EVIDENCE["pytest_run_id"]
    assert reviewed["resume_reviewed_rea_run_id"] == REVIEW_EVIDENCE["rea_run_id"]
