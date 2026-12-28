"""Regression contracts for sequential catalog refill and safe exhaustion.

These tests exercise the real refill builder with isolated durable-state fixtures.
They do not grant approval to repository catalog entries or execute child tasks.
"""
import json
from pathlib import Path

import pytest

from scripts import autonomous_task_refill as refill


def _write(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _task(task_id: str, *, approved: bool = True) -> dict:
    return {
        "id": task_id,
        "instruction": f"Run focused regression for {task_id}.",
        "allowed_paths": [f"tests/test_{task_id.replace('-', '_')}.py"],
        "execution_approved": approved,
    }


@pytest.fixture
def transition_builder(monkeypatch, tmp_path):
    tasks = [
        _task("task-one"),
        _task("task-two"),
        _task("task-three"),
    ]
    targets = {task["id"]: task["allowed_paths"][0] for task in tasks}
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: dict(targets))

    queue = _write(
        tmp_path / "queue.json",
        {"version": 1, "max_tasks_per_run": 1, "tasks": []},
    )
    catalog = _write(
        tmp_path / "catalog.json",
        {"version": 1, "max_additions_per_run": 1, "tasks": tasks},
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        },
    )
    return queue, catalog, state, tmp_path / "runtime.json", tasks


def _runtime_ids(path: Path) -> list[str]:
    return [item["id"] for item in json.loads(path.read_text(encoding="utf-8"))["tasks"]]


def test_next_cycle_selects_task_two_after_task_one_is_completed(transition_builder):
    queue, catalog, state, output, tasks = transition_builder

    first = refill.build_queue(queue, catalog, state, output)
    assert first["added_ids"] == [tasks[0]["id"]]
    assert first["queue_state"] == "READY"
    assert first["next_task_id"] == tasks[0]["id"]
    assert first["wait_reason"] is None
    assert _runtime_ids(output) == [tasks[0]["id"]]

    completed = json.loads(state.read_text(encoding="utf-8"))
    completed["completed"] = [tasks[0]["id"]]
    _write(state, completed)

    second = refill.build_queue(output, catalog, state, output)
    assert second["skipped_catalog_completed_ids"] == [tasks[0]["id"]]
    assert second["added_ids"] == [tasks[1]["id"]]
    assert second["queue_state"] == "READY"
    assert second["next_task_id"] == tasks[1]["id"]
    assert _runtime_ids(output) == [tasks[1]["id"]]


def test_next_cycle_skips_held_task_two_and_selects_task_three(transition_builder):
    queue, catalog, state, output, tasks = transition_builder
    first = refill.build_queue(queue, catalog, state, output)
    assert first["added_ids"] == [tasks[0]["id"]]

    state_data = json.loads(state.read_text(encoding="utf-8"))
    state_data["completed"] = [tasks[0]["id"]]
    state_data["recovery_ai"]["tasks"] = {
        tasks[1]["id"]: {"held": True, "resume_requires_review": True}
    }
    _write(state, state_data)

    second = refill.build_queue(output, catalog, state, output)
    assert tasks[1]["id"] in second["skipped_catalog_held_ids"]
    assert tasks[1]["id"] in second["skipped_catalog_review_ids"]
    assert second["added_ids"] == [tasks[2]["id"]]
    assert second["queue_state"] == "READY"
    assert second["next_task_id"] == tasks[2]["id"]
    assert _runtime_ids(output) == [tasks[2]["id"]]


def test_next_cycle_skips_unapproved_task_two_and_selects_task_three(transition_builder):
    queue, catalog, state, output, tasks = transition_builder
    first = refill.build_queue(queue, catalog, state, output)
    assert first["added_ids"] == [tasks[0]["id"]]

    catalog_data = json.loads(catalog.read_text(encoding="utf-8"))
    catalog_data["tasks"][1]["execution_approved"] = False
    _write(catalog, catalog_data)
    state_data = json.loads(state.read_text(encoding="utf-8"))
    state_data["completed"] = [tasks[0]["id"]]
    _write(state, state_data)

    second = refill.build_queue(output, catalog, state, output)
    assert second["skipped_catalog_unapproved_ids"] == [tasks[1]["id"]]
    assert second["added_ids"] == [tasks[2]["id"]]
    assert _runtime_ids(output) == [tasks[2]["id"]]


def test_completed_last_task_transitions_to_stable_empty_queue_without_replay(tmp_path, monkeypatch):
    only = _task("last-approved-task")
    monkeypatch.setattr(
        refill,
        "_deterministic_targets",
        lambda: {only["id"]: only["allowed_paths"][0]},
    )
    queue = _write(tmp_path / "queue.json", {"version": 1, "max_tasks_per_run": 1, "tasks": []})
    catalog = _write(
        tmp_path / "catalog.json",
        {"version": 1, "max_additions_per_run": 1, "tasks": [only]},
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        },
    )
    output = tmp_path / "runtime.json"

    initial = refill.build_queue(queue, catalog, state, output)
    assert initial["added_ids"] == [only["id"]]

    state_data = json.loads(state.read_text(encoding="utf-8"))
    state_data["completed"] = [only["id"]]
    _write(state, state_data)
    exhausted = refill.build_queue(output, catalog, state, output)
    assert exhausted["added"] == 0
    assert exhausted["total"] == 0
    assert exhausted["eligible_catalog_count"] == 0
    assert exhausted["exhaustion_reason"] == "no_eligible_catalog_tasks"
    assert exhausted["queue_state"] == "EXHAUSTED"
    assert exhausted["next_task_id"] is None
    assert exhausted["wait_reason"] == "no_eligible_catalog_tasks"
    assert _runtime_ids(output) == []

    repeated = refill.build_queue(output, catalog, state, output)
    assert repeated["added"] == 0
    assert repeated["exhaustion_reason"] == "no_eligible_catalog_tasks"
    assert repeated["queue_state"] == "EXHAUSTED"
    assert repeated["next_task_id"] is None
    assert _runtime_ids(output) == []


def test_empty_catalog_is_explicit_exhaustion_and_never_synthesizes_a_task(tmp_path, monkeypatch):
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    queue = _write(tmp_path / "queue.json", {"version": 1, "max_tasks_per_run": 1, "tasks": []})
    catalog = _write(
        tmp_path / "catalog.json",
        {"version": 1, "max_additions_per_run": 1, "tasks": []},
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        },
    )
    output = tmp_path / "runtime.json"

    report = refill.build_queue(queue, catalog, state, output)
    assert report["added"] == 0
    assert report["total"] == 0
    assert report["eligible_catalog_count"] == 0
    assert report["exhaustion_reason"] == "no_eligible_catalog_tasks"
    assert report["queue_state"] == "EXHAUSTED"
    assert report["next_task_id"] is None
    assert report["wait_reason"] == "no_eligible_catalog_tasks"
    assert _runtime_ids(output) == []


def test_distributed_loop_keeps_patch_and_deploy_automation_disabled():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")
    assert "AUTO_APPLY_PATCH: 'false'" in workflow
    assert "AUTO_DEPLOY: 'false'" in workflow
