from __future__ import annotations

import json

import pytest

from scripts.recovery_ai_manual_review import TASK_ID, review_held_catalog_task


def _inputs(tmp_path, task_id=TASK_ID, allowed_paths=None):
    fingerprint = "a" * 64
    if allowed_paths is None:
        allowed_paths = ["tests/test_autonomous_task_refill.py"]
    state = {
        "version": 1,
        "completed": [],
        "recovery_ai": {
            "schema_version": 1,
            "tasks": {
                task_id: {
                    "consecutive_failures": 1,
                    "last_category": "unknown",
                    "last_fingerprint": fingerprint,
                    "fingerprints": [fingerprint],
                    "same_fingerprint_attempts": 1,
                    "held": True,
                }
            },
            "checkpoint": None,
        },
    }
    catalog = {
        "version": 1,
        "tasks": [{
            "id": task_id,
            "instruction": "Add one focused refill regression test.",
            "allowed_paths": allowed_paths,
            "execution_approved": True,
        }],
    }
    state_path = tmp_path / ".autonomous-loop-state.json"
    catalog_path = tmp_path / "catalog.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    return state_path, catalog_path



def test_owner_confirmed_review_accepts_only_the_exact_readiness_task_and_path(tmp_path):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    state_path, catalog_path = _inputs(
        tmp_path, task_id=task_id, allowed_paths=["tests/test_render_client.py"],
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    unrelated = {
        "held": True,
        "last_category": "security",
        "last_decision_action": "HOLD",
        "last_fingerprint": "b" * 64,
    }
    state["recovery_ai"]["tasks"]["unrelated-task"] = unrelated
    state_path.write_text(json.dumps(state), encoding="utf-8")

    record = review_held_catalog_task(
        state_path, catalog_path, task_id,
        actor="nonkun12", cause_fixed=True, reviewed=True,
    )

    persisted = json.loads(state_path.read_text(encoding="utf-8"))["recovery_ai"]["tasks"][task_id]
    assert record["held"] is False
    assert record["resume_requires_review"] is False
    assert persisted == record
    after = json.loads(state_path.read_text(encoding="utf-8"))["recovery_ai"]["tasks"]
    assert after["unrelated-task"] == unrelated
    assert after["unrelated-task"]["held"] is True


def test_manual_review_rejects_readiness_task_with_any_other_path(tmp_path):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    state_path, catalog_path = _inputs(
        tmp_path, task_id=task_id, allowed_paths=["tests/test_other.py"],
    )
    with pytest.raises(ValueError, match="catalog approval"):
        review_held_catalog_task(
            state_path, catalog_path, task_id,
            actor="nonkun12", cause_fixed=True, reviewed=True,
        )


def test_owner_confirmed_review_clears_only_the_exact_held_task(tmp_path):
    state_path, catalog_path = _inputs(tmp_path)

    record = review_held_catalog_task(
        state_path, catalog_path, TASK_ID,
        actor="nonkun12", cause_fixed=True, reviewed=True,
    )

    persisted = json.loads(state_path.read_text(encoding="utf-8"))["recovery_ai"]["tasks"][TASK_ID]
    assert record["held"] is False
    assert record["resume_requires_review"] is False
    assert "resumed_at" in record
    assert "resume_reviewed_at" in record
    assert persisted == record


@pytest.mark.parametrize("actor", ["other-user", "", "NONKUN12"])
def test_manual_review_rejects_non_owner(tmp_path, actor):
    state_path, catalog_path = _inputs(tmp_path)
    with pytest.raises(ValueError, match="owner-only"):
        review_held_catalog_task(
            state_path, catalog_path, TASK_ID,
            actor=actor, cause_fixed=True, reviewed=True,
        )


@pytest.mark.parametrize(
    "cause_fixed,reviewed",
    [(False, True), (True, False), (False, False)],
)
def test_manual_review_requires_both_explicit_confirmations(tmp_path, cause_fixed, reviewed):
    state_path, catalog_path = _inputs(tmp_path)
    with pytest.raises(ValueError, match="confirmations"):
        review_held_catalog_task(
            state_path, catalog_path, TASK_ID,
            actor="nonkun12", cause_fixed=cause_fixed, reviewed=reviewed,
        )


def test_manual_review_rejects_any_other_task_id(tmp_path):
    state_path, catalog_path = _inputs(tmp_path)
    with pytest.raises(ValueError, match="review target"):
        review_held_catalog_task(
            state_path, catalog_path, "another-task",
            actor="nonkun12", cause_fixed=True, reviewed=True,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda task: task.update(execution_approved=False),
        lambda task: task.update(allowed_paths=["tests/test_other.py"]),
    ],
)
def test_manual_review_rejects_catalog_mismatch(tmp_path, mutation):
    state_path, catalog_path = _inputs(tmp_path)
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    mutation(catalog["tasks"][0])
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(ValueError, match="catalog approval"):
        review_held_catalog_task(
            state_path, catalog_path, TASK_ID,
            actor="nonkun12", cause_fixed=True, reviewed=True,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda record: record.update(held=False),
        lambda record: record.update(last_category="timeout"),
        lambda record: record.update(last_decision_action="REPAIR_ONCE"),
        lambda record: record.update(last_fingerprint="bad"),
        lambda record: record.update(same_fingerprint_attempts=2),
        lambda record: record.update(resume_requires_review=True),
    ],
)
def test_manual_review_fails_closed_on_durable_state_mismatch(tmp_path, mutation):
    state_path, catalog_path = _inputs(tmp_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    mutation(state["recovery_ai"]["tasks"][TASK_ID])
    state_path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="durable Recovery AI HOLD"):
        review_held_catalog_task(
            state_path, catalog_path, TASK_ID,
            actor="nonkun12", cause_fixed=True, reviewed=True,
        )



def test_one_time_review_push_title_matches_canonical_pr_title():
    from pathlib import Path

    canonical_title = "fix(recovery): align one-time review title across PR, workflow, and regression test"
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-loop-auto-recovery.yml"
    ).read_text(encoding="utf-8")
    assert f'expected = "{canonical_title}"' in workflow



def test_manual_review_reconciles_exact_already_resumed_task_into_goal_autopilot(tmp_path):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    allowed_paths = ["tests/test_render_client.py"]
    state_path, catalog_path = _inputs(
        tmp_path, task_id=task_id, allowed_paths=allowed_paths,
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    recovery_record = state["recovery_ai"]["tasks"][task_id]
    recovery_record.update(
        held=False,
        resume_requires_review=False,
        resumed_at="2026-12-30T23:30:55Z",
        resume_reviewed_at="2026-12-30T23:30:56Z",
    )
    unrelated = {
        "task_id": "unrelated-held-task",
        "status": "HELD",
        "execution_authorized": False,
        "instruction": "Do not change this task.",
        "allowed_paths": ["tests/test_other.py"],
    }
    state["goal_autopilot"] = {
        "safety_gate": True,
        "kill_switch": False,
        "tasks": [unrelated],
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")

    record = review_held_catalog_task(
        state_path, catalog_path, task_id,
        actor="nonkun12", cause_fixed=True, reviewed=True,
    )

    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    goal_tasks = persisted["goal_autopilot"]["tasks"]
    matches = [item for item in goal_tasks if item.get("task_id") == task_id]
    assert record["held"] is False
    assert record["resume_requires_review"] is False
    assert len(matches) == 1
    assert matches[0] == {
        "task_id": task_id,
        "status": "HELD",
        "execution_authorized": True,
        "instruction": "Add one focused refill regression test.",
        "allowed_paths": allowed_paths,
    }
    assert goal_tasks[0] == unrelated
    assert len(goal_tasks) == 2


def test_manual_review_rejects_conflicting_goal_autopilot_record(tmp_path):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    state_path, catalog_path = _inputs(
        tmp_path, task_id=task_id, allowed_paths=["tests/test_render_client.py"],
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["recovery_ai"]["tasks"][task_id].update(
        held=False,
        resume_requires_review=False,
        resumed_at="2026-12-30T23:30:55Z",
        resume_reviewed_at="2026-12-30T23:30:56Z",
    )
    state["goal_autopilot"] = {
        "safety_gate": True,
        "kill_switch": False,
        "tasks": [{
            "task_id": task_id,
            "status": "PENDING",
            "execution_authorized": True,
            "instruction": "Different instruction.",
            "allowed_paths": ["tests/test_other.py"],
        }],
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")

    with pytest.raises(ValueError, match="does not match exact catalog approval"):
        review_held_catalog_task(
            state_path, catalog_path, task_id,
            actor="nonkun12", cause_fixed=True, reviewed=True,
        )
