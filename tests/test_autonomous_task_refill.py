from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import autonomous_task_refill as refill
from scripts.autonomous_task_refill import build_queue, main


_TEST_DETERMINISTIC_TARGETS: dict[str, str] = {}
_ORIGINAL_DETERMINISTIC_TARGETS = refill._deterministic_targets


@pytest.fixture(autouse=True)
def _use_explicit_test_deterministic_targets(monkeypatch):
    _TEST_DETERMINISTIC_TARGETS.clear()
    monkeypatch.setattr(
        refill,
        "_deterministic_targets",
        lambda: dict(_TEST_DETERMINISTIC_TARGETS),
    )


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _task(task_id: str) -> dict:
    return {"id": task_id, "instruction": "Run a focused regression test.", "allowed_paths": ["tests/test_example.py"], "execution_approved": True}


def _inputs(tmp_path: Path, *, max_tasks=4, existing=None, candidates=None):
    existing = existing or []
    candidates = candidates or []
    for task in [*existing, *candidates]:
        paths = task.get("allowed_paths", [])
        if isinstance(task.get("id"), str) and isinstance(paths, list) and len(paths) == 1 and isinstance(paths[0], str):
            _TEST_DETERMINISTIC_TARGETS[task["id"]] = paths[0]
    queue = _write(tmp_path / "queue.json", {"version": 1, "max_tasks_per_run": max_tasks, "tasks": existing})
    catalog = _write(tmp_path / "catalog.json", {"version": 1, "max_additions_per_run": 2, "tasks": candidates})
    completed = _write(tmp_path / "state.json", {"version": 1, "completed": [], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}})
    return queue, catalog, completed


def test_refill_prefers_only_exact_deterministic_catalog_targets(tmp_path: Path, monkeypatch):
    deterministic = _task("deterministic-ready")
    deterministic["allowed_paths"] = ["tests/test_autonomous_task_refill.py"]
    model_required = _task("model-required-ready")
    queue, catalog, completed = _inputs(tmp_path, candidates=[deterministic, model_required])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {"deterministic-ready": "tests/test_autonomous_task_refill.py"})
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["deterministic-ready"]
    assert report["skipped_catalog_model_required_ids"] == ["model-required-ready"]
    assert report["deterministic_classifier_available"] is True
    assert [task["id"] for task in result["tasks"]] == ["deterministic-ready"]



def test_refill_admits_model_required_task_only_with_exact_runner_local_lfm3(monkeypatch, tmp_path: Path):
    task = _task("model-required-ready")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["model-required-ready"]
    assert report["skipped_catalog_model_required_ids"] == []
    assert [item["id"] for item in result["tasks"]] == ["model-required-ready"]



def test_refill_blocks_model_required_task_until_local_lfm3_inference_is_verified(monkeypatch, tmp_path: Path):
    task = _task("model-required-ready")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "false")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)

    assert report["added_ids"] == []
    assert report["skipped_catalog_model_required_ids"] == ["model-required-ready"]
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []



def test_refill_blocks_model_required_task_for_remote_or_unverified_provider(monkeypatch, tmp_path: Path):
    task = _task("model-required-ready")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://example.com:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == []
    assert report["skipped_catalog_model_required_ids"] == ["model-required-ready"]
    assert result["tasks"] == []


def test_refill_drops_existing_tasks_without_exact_deterministic_target(tmp_path: Path, monkeypatch):
    queued = _task("model-required-existing")
    queue, catalog, completed = _inputs(tmp_path, existing=[queued], candidates=[queued])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {"deterministic-only": "tests/test_example.py"})
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["retained_existing"] == 0
    assert report["skipped_model_free_existing_ids"] == ["model-required-existing"]
    assert result["tasks"] == []



def test_refill_adds_only_uncompleted_catalog_tasks_within_cap(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-existing")],
        candidates=[_task("task-existing"), _task("task-new-one"), _task("task-new-two"), _task("task-new-three")],
    )
    state = _write(tmp_path / "state.json", {"version": 1, "completed": ["task-new-two"], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}})
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    result = json.loads(output.read_text(encoding="utf-8"))
    ids = [task["id"] for task in result["tasks"]]
    assert report["added"] == 2
    assert ids == ["task-existing", "task-new-one", "task-new-three"]
    assert queue.read_text(encoding="utf-8") != output.read_text(encoding="utf-8")


@pytest.mark.parametrize("max_tasks", [0, -1, 5, "4", True, 1.5])
def test_refill_rejects_invalid_runtime_task_limit(tmp_path: Path, max_tasks):
    queue, catalog, completed = _inputs(tmp_path, max_tasks=max_tasks, candidates=[_task("task-new-one")])
    with pytest.raises(ValueError, match="max_tasks_per_run"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")


def test_refill_fails_closed_on_unsafe_path(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-unsafe"), "allowed_paths": ["../secret.txt"]}],
    )
    with pytest.raises(ValueError, match="forbidden"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")


@pytest.mark.parametrize(
    "path",
    [
        "tests//test_example.py",
        "./tests/test_example.py",
        "tests/../secret.py",
        "C:/secret.py",
        "c:relative-secret.py",
        "tests/\\x00bad.py",
        "tests/\x00bad.py",
    ],
)
def test_refill_rejects_ambiguous_or_traversal_paths(tmp_path: Path, path: str):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-path"), "allowed_paths": [path]}],
    )
    with pytest.raises(ValueError, match="allowed path"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")


@pytest.mark.parametrize(
    "path",
    [
        "../tests/test_a.py",
        "tests/../core/x.py",
        "core/ai_speaker.py",
        "scripts/x.py",
        ".github/autonomous-loop-tasks.json",
        "tests/helper.py",
        "tests/test_a.txt",
        "tests/sub/test_a.py",
        "tests",
        "TESTS/test_a.py",
        "tests/test_a.py ",
        "tests//test_a.py",
        "./tests/test_a.py",
        "uhip/tests/sub/test_a.py",
    ],
)
def test_refill_rejects_every_non_allowlisted_path(tmp_path: Path, path: str):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-path"), "allowed_paths": [path]}],
    )
    with pytest.raises(ValueError, match="forbidden allowed path"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")


@pytest.mark.parametrize("path", ["tests/test_a.py", "uhip/tests/test_a.py"])
def test_refill_accepts_only_allowlisted_test_files(tmp_path: Path, path: str):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-path"), "allowed_paths": [path]}],
    )
    build_queue(queue, catalog, completed, tmp_path / "runtime.json")
    result = json.loads((tmp_path / "runtime.json").read_text(encoding="utf-8"))
    assert result["tasks"][0]["allowed_paths"] == [path]


def test_refill_skips_catalog_task_without_explicit_execution_approval(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[
            {**_task("task-review-only"), "execution_approved": False},
            {key: value for key, value in _task("legacy-unapproved-task").items() if key != "execution_approved"},
            _task("explicitly-approved-task"),
        ],
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["explicitly-approved-task"]
    assert report["eligible_catalog_ids"] == ["explicitly-approved-task"]
    assert report["skipped_catalog_unapproved_ids"] == ["legacy-unapproved-task", "task-review-only"]
    assert [task["id"] for task in result["tasks"]] == ["explicitly-approved-task"]


@pytest.mark.parametrize("approval", ["true", 1, None, [], {}])
def test_refill_treats_malformed_catalog_execution_approval_as_unapproved(tmp_path: Path, approval):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-invalid-approval"), "execution_approved": approval}],
    )
    output = tmp_path / "runtime.json"
    report = build_queue(queue, catalog, completed, output)
    assert report["added_ids"] == []
    assert report["eligible_catalog_ids"] == []
    assert report["skipped_catalog_unapproved_ids"] == ["task-invalid-approval"]
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []


def test_refill_treats_missing_catalog_execution_approval_as_unapproved(tmp_path: Path):
    unapproved = _task("task-missing-approval")
    unapproved.pop("execution_approved")
    queue, catalog, completed = _inputs(tmp_path, candidates=[unapproved])
    report = build_queue(queue, catalog, completed, tmp_path / "runtime.json")
    assert report["added_ids"] == []
    assert report["eligible_catalog_ids"] == []
    assert report["skipped_catalog_unapproved_ids"] == ["task-missing-approval"]


def test_refill_drops_existing_queue_entries_without_explicit_execution_approval(tmp_path: Path):
    unapproved = _task("task-existing-missing-approval")
    unapproved.pop("execution_approved")
    queue, catalog, completed = _inputs(tmp_path, existing=[unapproved])
    output = tmp_path / "runtime.json"
    report = build_queue(queue, catalog, completed, output)
    assert report["retained_existing"] == 0
    assert report["skipped_unapproved_ids"] == ["task-existing-missing-approval"]
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []




def test_refill_retains_catalog_approved_existing_task_across_two_runs(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-approved-existing")],
        candidates=[_task("task-approved-existing"), _task("task-new")],
    )
    first_output = tmp_path / "runtime-first.json"
    second_output = tmp_path / "runtime-second.json"

    first = build_queue(queue, catalog, completed, first_output)
    second = build_queue(first_output, catalog, completed, second_output)

    first_tasks = json.loads(first_output.read_text(encoding="utf-8"))["tasks"]
    second_tasks = json.loads(second_output.read_text(encoding="utf-8"))["tasks"]
    assert first["retained_existing"] == 1
    assert second["retained_existing"] == 2
    assert [task["id"] for task in first_tasks] == ["task-approved-existing", "task-new"]
    assert [task["id"] for task in second_tasks] == ["task-approved-existing", "task-new"]
    assert all("execution_approved" not in task for task in second_tasks)


def test_refill_rejects_duplicate_catalog_ids(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-same"), _task("task-same")],
    )
    with pytest.raises(ValueError, match="duplicate"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")


def test_refill_rejects_duplicate_existing_queue_ids(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-same"), _task("task-same")],
    )
    with pytest.raises(ValueError, match="duplicate"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")



def test_refill_omits_held_existing_queue_entries_without_clearing_hold(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-held-existing")],
        candidates=[_task("task-held-existing"), _task("task-ready-new")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {"task-held-existing": {"held": True}},
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    result = json.loads(output.read_text(encoding="utf-8"))
    persisted_state = json.loads(state.read_text(encoding="utf-8"))

    assert report["skipped_held_ids"] == ["task-held-existing"]
    assert report["added_ids"] == ["task-ready-new"]
    assert [task["id"] for task in result["tasks"]] == ["task-ready-new"]
    assert persisted_state["recovery_ai"]["tasks"]["task-held-existing"]["held"] is True


def test_refill_skips_recovery_ai_held_catalog_tasks(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[
            _task("task-held-one"),
            _task("task-ready-one"),
            _task("task-held-two"),
        ],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    "task-held-one": {"held": True},
                    "task-held-two": {"held": True},
                    "task-ready-one": {"held": False},
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["task-ready-one"]
    assert [task["id"] for task in result["tasks"]] == ["task-ready-one"]


def test_refill_fails_closed_when_recovery_ai_state_is_missing(tmp_path: Path):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-ready-one")])
    state = _write(tmp_path / "state.json", {"version": 1, "completed": []})

    with pytest.raises(ValueError, match="Recovery AI state is missing"):
        build_queue(queue, catalog, state, tmp_path / "runtime.json")

    assert not (tmp_path / "runtime.json").exists()


@pytest.mark.parametrize("schema_version", [True, 1.0, "1", 2])
def test_refill_fails_closed_on_non_integer_or_unsupported_recovery_ai_schema(tmp_path: Path, schema_version):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-ready-one")])
    state = _write(
        tmp_path / "state.json",
        {"version": 1, "completed": [], "recovery_ai": {"schema_version": schema_version, "tasks": {}, "checkpoint": None}},
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="Recovery AI state is invalid"):
        build_queue(queue, catalog, state, output)

    assert not output.exists()


def test_refill_fails_closed_on_invalid_recovery_ai_schema(tmp_path: Path):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-ready-one")])
    state = _write(
        tmp_path / "state.json",
        {"version": 1, "completed": [], "recovery_ai": {"schema_version": 2, "tasks": {}, "checkpoint": None}},
    )

    with pytest.raises(ValueError, match="Recovery AI state is invalid"):
        build_queue(queue, catalog, state, tmp_path / "runtime.json")

    assert not (tmp_path / "runtime.json").exists()


def test_refill_fails_closed_on_malformed_recovery_ai_task_entry(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-ready-one")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {"task-bad": "not-an-object"},
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="invalid Recovery AI task state"):
        build_queue(queue, catalog, state, output)

    assert not output.exists()


def test_refill_fails_closed_on_invalid_recovery_ai_held_flag(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-ready-one")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {"task-ready-one": {"held": "false"}},
                "checkpoint": None,
            },
        },
    )

    with pytest.raises(ValueError, match="held flag"):
        build_queue(queue, catalog, state, tmp_path / "runtime.json")



def test_refill_skips_tasks_requiring_post_resume_review(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-review-existing")],
        candidates=[_task("task-review-existing"), _task("task-review-new"), _task("task-ready-new")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    "task-review-existing": {
                        "held": False,
                        "resume_requires_review": True,
                    },
                    "task-review-new": {
                        "held": False,
                        "resume_requires_review": True,
                    },
                    "task-ready-new": {
                        "held": False,
                        "resume_requires_review": False,
                    },
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["skipped_review_ids"] == ["task-review-existing"]
    assert report["added_ids"] == ["task-ready-new"]
    assert [task["id"] for task in result["tasks"]] == ["task-ready-new"]
    persisted_state = json.loads(state.read_text(encoding="utf-8"))
    assert persisted_state["recovery_ai"]["tasks"]["task-review-existing"]["resume_requires_review"] is True
    assert persisted_state["recovery_ai"]["tasks"]["task-review-new"]["resume_requires_review"] is True


def test_refill_fails_closed_on_invalid_resume_review_flag(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-review-invalid"), _task("task-ready-new")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    "task-review-invalid": {
                        "held": False,
                        "resume_requires_review": "false",
                    },
                },
                "checkpoint": None,
            },
        },
    )

    with pytest.raises(ValueError, match="resume review flag"):
        build_queue(queue, catalog, state, tmp_path / "runtime.json")

    assert not (tmp_path / "runtime.json").exists()


def test_refill_drops_completed_existing_entries_and_refills_with_new_work(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[_task("task-completed")],
        candidates=[_task("task-completed"), _task("task-next")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": ["task-completed"],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["skipped_catalog_completed_ids"] == ["task-completed"]
    assert report["retained_existing"] == 0
    assert report["added_ids"] == ["task-next"]
    assert [task["id"] for task in result["tasks"]] == ["task-next"]


def test_refill_reports_catalog_exhaustion_by_durable_state(tmp_path: Path):
    queue, catalog, _ = _inputs(
        tmp_path,
        existing=[_task("task-done")],
        candidates=[
            _task("task-done"),
            _task("task-held"),
            _task("task-review"),
        ],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": ["task-done"],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    "task-held": {"held": True},
                    "task-review": {"resume_requires_review": True},
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)

    assert report["added"] == 0
    assert report["total"] == 0
    assert report["eligible_catalog_count"] == 0
    assert report["eligible_catalog_ids"] == []
    assert report["exhaustion_reason"] == "no_eligible_catalog_tasks"
    assert report["skipped_catalog_completed_ids"] == ["task-done"]
    assert report["skipped_catalog_held_ids"] == ["task-held"]
    assert report["skipped_catalog_review_ids"] == ["task-review"]
    assert report["skipped_catalog_already_queued_ids"] == ["task-done"]
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []



def test_refill_prioritizes_repeated_failures_from_registered_sanitized_history(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-alpha"), _task("task-beta"), _task("task-gamma")],
    )
    history = tmp_path / "history.jsonl"
    history.write_text("\n".join([
        json.dumps({"kind": "success", "task_id": "task-alpha", "detail": "secret should never be copied"}),
        json.dumps({"kind": "failure", "task_id": "task-beta", "detail": "raw token=secret"}),
        json.dumps({"kind": "failure", "task_id": "task-beta", "detail": "another raw exception"}),
        json.dumps({"kind": "repair", "task_id": "task-gamma"}),
        json.dumps({"kind": "failure", "task_id": "task-unknown", "detail": "must be ignored"}),
        "{malformed json",
    ]) + "\n", encoding="utf-8")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output, history)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["task-beta", "task-gamma"]
    assert report["feedback_priority_scores"] == {"task-beta": 6, "task-gamma": 1}
    assert report["feedback_signal_counts"] == {
        "task-beta": {"failure": 2},
        "task-gamma": {"repair": 1},
    }
    assert "secret" not in json.dumps(result)
    assert "task-unknown" not in json.dumps(report)


def test_refill_ignores_malformed_or_unregistered_history_and_preserves_catalog_order(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-alpha"), _task("task-beta")],
    )
    history = tmp_path / "history.jsonl"
    history.write_text("\n".join([
        json.dumps({"kind": "failure", "task_id": "task-not-registered"}),
        json.dumps({"kind": "unknown-kind", "task_id": "task-alpha"}),
        "{not json",
    ]) + "\n", encoding="utf-8")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output, history)

    assert report["added_ids"] == ["task-alpha", "task-beta"]
    assert report["feedback_priority_scores"] == {"task-alpha": 0, "task-beta": 0}
    assert report["feedback_policy"] == "failure*3+repair-success; registered catalog IDs only"



def test_history_priority_never_bypasses_hold_completed_or_resume_review(tmp_path: Path):
    queue, catalog, _ = _inputs(
        tmp_path,
        candidates=[
            _task("task-held-high"),
            _task("task-completed-high"),
            _task("task-review-high"),
            _task("task-ready-low"),
        ],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": ["task-completed-high"],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    "task-held-high": {"held": True},
                    "task-review-high": {"resume_requires_review": True},
                },
                "checkpoint": None,
            },
        },
    )
    history = tmp_path / "history.jsonl"
    history.write_text("\n".join([
        json.dumps({"kind": "failure", "task_id": "task-held-high"}) ,
        json.dumps({"kind": "failure", "task_id": "task-held-high"}),
        json.dumps({"kind": "failure", "task_id": "task-completed-high"}),
        json.dumps({"kind": "failure", "task_id": "task-review-high"}),
        json.dumps({"kind": "success", "task_id": "task-ready-low"}),
    ]) + "\n", encoding="utf-8")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output, history)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert [task["id"] for task in result["tasks"]] == ["task-ready-low"]
    assert report["added_ids"] == ["task-ready-low"]
    # Real JSONL newlines are required: this verifies the success signal is read
    # and changes the priority score rather than silently parsing a malformed line.
    assert report["feedback_priority_scores"] == {"task-ready-low": -1}
    assert report["skipped_catalog_held_ids"] == ["task-held-high"]
    assert report["skipped_catalog_completed_ids"] == ["task-completed-high"]
    assert report["skipped_catalog_review_ids"] == ["task-review-high"]


def test_refill_ignores_history_with_invalid_utf8_without_exposing_content(tmp_path: Path):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[_task("task-alpha"), _task("task-beta")],
    )
    history = tmp_path / "history.jsonl"
    history.write_bytes(b"\xff\xfe\xfa")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output, history)

    assert report["added_ids"] == ["task-alpha", "task-beta"]
    assert report["feedback_priority_scores"] == {"task-alpha": 0, "task-beta": 0}


def test_refill_selects_exactly_four_new_catalog_tasks_when_older_tasks_are_completed(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[1]
    catalog_source = repo_root / ".github" / "autonomous-loop-task-catalog.json"
    catalog_data = json.loads(catalog_source.read_text(encoding="utf-8"))
    expected_ids = [
        "control-tower-decision-malformed-evidence-sha",
        "control-tower-decision-priority-type-boundaries",
        "task-refill-feedback-history-skips-malformed-lines",
        "proposal-generator-fails-closed-on-malformed-issue-record",
    ]
    assert catalog_data["max_additions_per_run"] == 4
    catalog_ids = [task["id"] for task in catalog_data["tasks"]]
    assert [task_id for task_id in catalog_ids if task_id in expected_ids] == expected_ids
    # This test models four explicitly approved tasks without mutating the
    # repository catalog or granting approval to real production entries.
    deterministic_test_paths = {
        "control-tower-decision-malformed-evidence-sha": "tests/test_control_tower_decision.py",
        "control-tower-decision-priority-type-boundaries": "tests/test_control_tower_decision.py",
        "task-refill-feedback-history-skips-malformed-lines": "tests/test_autonomous_task_refill.py",
        "proposal-generator-fails-closed-on-malformed-issue-record": "tests/test_autonomous_task_proposals.py",
    }
    for task in catalog_data["tasks"]:
        if task["id"] in expected_ids:
            task["execution_approved"] = True
            _TEST_DETERMINISTIC_TARGETS[task["id"]] = deterministic_test_paths[task["id"]]
    catalog = _write(tmp_path / "catalog.json", catalog_data)

    queue = _write(
        tmp_path / "queue.json",
        {"version": 1, "max_tasks_per_run": 4, "tasks": []},
    )
    completed = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [
                task["id"]
                for task in catalog_data["tasks"]
                if task["id"] not in expected_ids
            ],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
        },
    )
    output = tmp_path / "runtime.json"
    queue_before = queue.read_text(encoding="utf-8")

    report = build_queue(queue, catalog, completed, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["added"] == 4
    assert report["added_ids"] == expected_ids
    assert report["total"] == 4
    assert [task["id"] for task in runtime["tasks"]] == expected_ids
    assert all(task["allowed_paths"] == [f"tests/{name}"] for task, name in zip(
        runtime["tasks"],
        [
            "test_control_tower_decision.py",
            "test_control_tower_decision.py",
            "test_autonomous_task_refill.py",
            "test_autonomous_task_proposals.py",
        ],
        strict=True,
    ))
    assert queue.read_text(encoding="utf-8") == queue_before

def test_main_reports_blocked_on_invalid_catalog_without_writing_output(tmp_path: Path, monkeypatch, capsys):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-ready-one")])
    catalog.write_text("{invalid json", encoding="utf-8")
    output = tmp_path / "runtime.json"
    output.write_text("preserve existing output", encoding="utf-8")
    output_before = output.read_bytes()

    monkeypatch.setattr(
        "sys.argv",
        [
            "autonomous_task_refill",
            "--queue", str(queue),
            "--catalog", str(catalog),
            "--completed-state", str(completed),
            "--output", str(output),
        ],
    )

    assert main() == 2
    report = json.loads(capsys.readouterr().out.strip())
    assert report["status"] == "BLOCKED"
    assert report["exception_class"] == "ValueError"
    assert report["exception_frames"]
    assert all(set(frame) == {"file", "line", "function"} for frame in report["exception_frames"])
    assert report["raw_error_included"] is False
    assert "invalid json" not in json.dumps(report)
    assert output.read_bytes() == output_before



def test_read_json_rejects_non_object_json_root(tmp_path: Path):
    source = tmp_path / "catalog.json"
    source.write_text('["not", "an", "object"]', encoding="utf-8")

    from scripts.autonomous_task_refill import read_json

    with pytest.raises(ValueError, match="JSON root must be an object"):
        read_json(source)

def test_main_adds_execution_approved_catalog_task_on_success(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-cli-new"), "execution_approved": True}],
    )
    output = tmp_path / "runtime.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "autonomous_task_refill",
            "--queue", str(queue),
            "--catalog", str(catalog),
            "--completed-state", str(completed),
            "--output", str(output),
        ],
    )

    assert main() == 0
    report = json.loads(capsys.readouterr().out.strip())
    assert report["added_ids"] == ["task-cli-new"]
    assert report["added"] == 1
    runtime = json.loads(output.read_text(encoding="utf-8"))
    assert any(task["id"] == "task-cli-new" for task in runtime["tasks"])


@pytest.mark.parametrize("instruction", ["", "   ", "x" * 5001])
def test_refill_rejects_empty_whitespace_and_overlong_instructions(tmp_path: Path, instruction: str):
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[{**_task("task-invalid-instruction"), "instruction": instruction}],
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="invalid task instruction"):
        build_queue(queue, catalog, completed, output)

    assert not output.exists()


@pytest.mark.parametrize("target", ["queue", "catalog"])
def test_refill_rejects_non_list_tasks_in_queue_or_catalog(tmp_path: Path, target: str):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-valid")])
    source = queue if target == "queue" else catalog
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["tasks"] = {"unexpected": "object"}
    source.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="queue and catalog tasks must be lists"):
        build_queue(queue, catalog, completed, output)

    assert not output.exists()


def test_refill_skips_goal_autopilot_held_catalog_tasks_without_clearing_hold(tmp_path: Path):
    queue, catalog, _ = _inputs(
        tmp_path,
        existing=[_task("task-goal-held")],
        candidates=[_task("task-goal-held"), _task("task-independent-ready")],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": {
                "goal_id": "goal-1",
                "tasks": [
                    {"task_id": "task-goal-held", "status": "HELD"},
                    {"task_id": "task-independent-ready", "status": "PENDING"},
                ],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))
    persisted = json.loads(state.read_text(encoding="utf-8"))

    assert report["skipped_goal_blocked_ids"] == ["task-goal-held"]
    assert report["skipped_catalog_goal_blocked_ids"] == ["task-goal-held"]
    assert report["added_ids"] == ["task-independent-ready"]
    assert [task["id"] for task in runtime["tasks"]] == ["task-independent-ready"]
    assert persisted["goal_autopilot"]["tasks"][0]["status"] == "HELD"


@pytest.mark.parametrize(
    "goal_autopilot",
    [[], {"tasks": "not-a-list"}, {"tasks": [{"task_id": "bad id", "status": "HELD"}]}],
)
def test_refill_fails_closed_on_malformed_goal_autopilot_state(tmp_path: Path, goal_autopilot):
    queue, catalog, _ = _inputs(tmp_path, candidates=[_task("task-ready-one")])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": goal_autopilot,
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="GoalAutopilot"):
        build_queue(queue, catalog, state, output)

    assert not output.exists()


def test_refill_selected_task_id_emits_only_the_exact_approved_target(tmp_path: Path):
    first = _task("task-first-ready")
    selected = _task("task-selected-ready")
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[first, selected],
    )
    output = tmp_path / "runtime.json"

    report = build_queue(
        queue, catalog, completed, output,
        selected_task_id="task-selected-ready",
    )
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["selected_task_id"] == "task-selected-ready"
    assert report["added_ids"] == ["task-selected-ready"]
    assert [task["id"] for task in runtime["tasks"]] == ["task-selected-ready"]


def test_refill_selected_task_id_fails_closed_when_not_eligible(tmp_path: Path):
    selected = _task("task-selected-held")
    queue, catalog, completed = _inputs(tmp_path, candidates=[selected])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {"task-selected-held": {"held": True, "hold_reason": "repair_budget_exhausted"}},
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="RECOVERY_AI_HOLD.*repair_budget_exhausted"):
        build_queue(
            queue, catalog, state, output,
            selected_task_id="task-selected-held",
        )

    assert not output.exists()



@pytest.mark.parametrize("status", ["COMPLETED"])
def test_refill_skips_goal_autopilot_completed_without_top_level_completed_entry(tmp_path: Path, status: str):
    task = _task("goal-completed-task")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": {"tasks": [{"task_id": task["id"], "status": status}]},
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)

    assert report["added_ids"] == []
    assert report["eligible_catalog_ids"] == []
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []


@pytest.mark.parametrize(
    "statuses",
    [
        ["PENDING", "PENDING"],
        ["HELD", "PENDING"],
        ["COMPLETED", "PENDING"],
    ],
)
def test_refill_rejects_duplicate_goal_autopilot_task_ids_without_writing_output(tmp_path: Path, statuses):
    task = _task("goal-duplicate-task")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": {"tasks": [
                {"task_id": task["id"], "status": statuses[0]},
                {"task_id": task["id"], "status": statuses[1]},
            ]},
        },
    )
    output = tmp_path / "runtime.json"
    with pytest.raises(ValueError, match="duplicate GoalAutopilot task ID"):
        build_queue(queue, catalog, state, output)
    assert not output.exists()



def test_refill_adds_independent_test_only_task_while_recovery_hold_and_review_remain_blocked(tmp_path: Path):
    held = _task("recovery-held-test-only")
    review = _task("recovery-review-required-test-only")
    independent = _task("independent-test-only-ready")
    for task in (held, review, independent):
        task["allowed_paths"] = ["tests/test_autonomous_task_refill.py"]
    queue, catalog, _ = _inputs(
        tmp_path,
        candidates=[held, review, independent],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    held["id"]: {"held": True},
                    review["id"]: {"held": False, "resume_requires_review": True},
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == [independent["id"]]
    assert report["skipped_catalog_held_ids"] == [held["id"]]
    assert report["skipped_catalog_review_ids"] == [review["id"]]
    assert report["eligible_catalog_ids"] == [independent["id"]]
    assert [task["id"] for task in runtime["tasks"]] == [independent["id"]]

def test_refill_skips_goal_autopilot_in_progress_task_to_prevent_duplicate_execution(tmp_path: Path):
    active = _task("goal-in-progress-task")
    independent = _task("goal-independent-ready")
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[active, independent],
    )
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": {
                "tasks": [
                    {"task_id": active["id"], "status": "IN_PROGRESS"},
                    {"task_id": independent["id"], "status": "PENDING"},
                ],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == [independent["id"]]
    assert report["skipped_catalog_goal_blocked_ids"] == [active["id"]]
    assert report["eligible_catalog_ids"] == [independent["id"]]
    assert [task["id"] for task in runtime["tasks"]] == [independent["id"]]

def test_refill_reports_catalog_exhaustion_when_only_goal_task_is_in_progress(tmp_path: Path):
    active = _task("goal-only-in-progress")
    queue, catalog, _ = _inputs(tmp_path, candidates=[active])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
            "goal_autopilot": {
                "tasks": [{"task_id": active["id"], "status": "IN_PROGRESS"}],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output)

    assert report["added"] == 0
    assert report["eligible_catalog_count"] == 0
    assert report["eligible_catalog_ids"] == []
    assert report["skipped_catalog_goal_blocked_ids"] == [active["id"]]
    assert report["exhaustion_reason"] == "no_eligible_catalog_tasks"
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []


def test_refill_allows_only_exact_review_gap_deterministic_target(tmp_path: Path, monkeypatch):
    reviewed = _task("review-coverage-gap-4d4b38db3b")
    unrelated = _task("review-coverage-gap-not-approved")
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[reviewed, unrelated],
    )
    monkeypatch.setattr(
        refill,
        "_deterministic_targets",
        lambda: {"review-coverage-gap-4d4b38db3b": "tests/test_example.py"},
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["review-coverage-gap-4d4b38db3b"]
    assert report["skipped_catalog_model_required_ids"] == [
        "review-coverage-gap-not-approved"
    ]
    assert [task["id"] for task in runtime["tasks"]] == [
        "review-coverage-gap-4d4b38db3b"
    ]


def test_refill_allows_only_exact_reviewed_goal_held_resume(tmp_path: Path):
    task = _task("review-coverage-gap-4d4b38db3b")
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-01T04:59:00Z",
                        "resume_reviewed_at": "2026-12-01T05:00:00Z",
                    },
                },
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [{
                    "task_id": task["id"],
                    "status": "HELD",
                    "execution_authorized": True,
                    "instruction": task["instruction"],
                    "allowed_paths": task["allowed_paths"],
                }],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output, resume_task_id=task["id"])

    assert report["resume_task_id"] == task["id"]
    assert [item["id"] for item in json.loads(output.read_text(encoding="utf-8"))["tasks"]] == [task["id"]]


def test_refill_classifies_reviewed_resume_without_deterministic_target(tmp_path: Path, monkeypatch):
    task = _task("review-coverage-gap-4f1b715515")
    task["allowed_paths"] = ["tests/test_stocks.py"]
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-03T12:00:00Z",
                        "resume_reviewed_at": "2026-12-03T12:01:00Z",
                    },
                },
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [{
                    "task_id": task["id"],
                    "status": "HELD",
                    "execution_authorized": True,
                    "instruction": task["instruction"],
                    "allowed_paths": task["allowed_paths"],
                }],
            },
        },
    )
    output = tmp_path / "runtime.json"
    original_queue = queue.read_text(encoding="utf-8")
    original_catalog = catalog.read_text(encoding="utf-8")
    original_state = state.read_text(encoding="utf-8")

    with pytest.raises(
        refill.RefillBlocked,
        match=r"MODEL_REQUIRED task_id=review-coverage-gap-4f1b715515 reason=no_exact_deterministic_target",
    ) as exc_info:
        build_queue(queue, catalog, state, output, resume_task_id=task["id"])

    assert exc_info.value.code == "MODEL_REQUIRED"
    assert exc_info.value.task_id == task["id"]
    assert exc_info.value.reason == "no_exact_deterministic_target"
    assert not output.exists()
    assert queue.read_text(encoding="utf-8") == original_queue
    assert catalog.read_text(encoding="utf-8") == original_catalog
    assert state.read_text(encoding="utf-8") == original_state


def test_refill_blocks_goal_held_resume_without_completed_review(tmp_path: Path):
    task = _task("review-coverage-gap-4d4b38db3b")
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {task["id"]: {"held": False, "resume_requires_review": True}},
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [{
                    "task_id": task["id"],
                    "status": "HELD",
                    "execution_authorized": True,
                    "instruction": task["instruction"],
                    "allowed_paths": task["allowed_paths"],
                }],
            },
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="resume_timestamp_missing"):
        build_queue(queue, catalog, state, output, resume_task_id=task["id"])
    assert not output.exists()



def test_refill_allows_exact_reviewed_recovery_ai_resume_without_goal_ledger(tmp_path: Path):
    task = _task("review-coverage-gap-4d4b38db3b")
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-01T05:00:00Z",
                        "resume_reviewed_at": "2026-12-01T05:01:00Z",
                    },
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output, resume_task_id=task["id"])

    assert report["resume_task_id"] == task["id"]
    assert [item["id"] for item in json.loads(output.read_text(encoding="utf-8"))["tasks"]] == [task["id"]]


def test_refill_blocks_recovery_ai_resume_without_resume_timestamp(tmp_path: Path):
    task = _task("review-coverage-gap-4d4b38db3b")
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resume_reviewed_at": "2026-12-01T05:01:00Z",
                    },
                },
                "checkpoint": None,
            },
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="resume_review_pending|resume_timestamp_missing|review_timestamp_missing"):
        build_queue(queue, catalog, state, output, resume_task_id=task["id"])
    assert not output.exists()


def test_refill_parks_no_change_tasks_but_allows_explicit_selected_retry(tmp_path: Path):
    task = _task("task-no-change")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    state = json.loads(completed.read_text(encoding="utf-8"))
    state["no_change_review"] = [task["id"]]
    _write(completed, state)
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    assert report["added_ids"] == []
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []

    retry_output = tmp_path / "retry.json"
    retry = build_queue(queue, catalog, completed, retry_output, selected_task_id=task["id"])
    assert retry["added_ids"] == [task["id"]]
    assert [item["id"] for item in json.loads(retry_output.read_text(encoding="utf-8"))["tasks"]] == [task["id"]]


@pytest.mark.parametrize("bad_value", ["task-no-change", ["bad id"], ["task-valid", "task-valid"], [None]])
def test_refill_fails_closed_on_malformed_no_change_review_state(tmp_path: Path, bad_value):
    queue, catalog, completed = _inputs(tmp_path, candidates=[_task("task-valid")])
    state = json.loads(completed.read_text(encoding="utf-8"))
    state["no_change_review"] = bad_value
    _write(completed, state)

    with pytest.raises(ValueError, match="no_change_review"):
        build_queue(queue, catalog, completed, tmp_path / "runtime.json")



def test_refill_enforces_workflow_run_limit_before_adding_new_work(tmp_path: Path):
    existing = _task("task-existing-approved")
    addition = _task("task-new-approved")
    queue, catalog, completed = _inputs(
        tmp_path,
        existing=[existing],
        candidates=[existing, addition],
        max_tasks=4,
    )
    output = tmp_path / "runtime.json"

    report = build_queue(
        queue, catalog, completed, output, max_tasks_override=1,
    )
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["retained_existing"] == 1
    assert report["added"] == 0
    assert report["skipped_limit_ids"] == ["task-new-approved"]
    assert result["max_tasks_per_run"] == 1
    assert [task["id"] for task in result["tasks"]] == ["task-existing-approved"]


@pytest.mark.parametrize(
    ("env_name", "env_value"),
    [
        ("RSI_LOCAL_MODEL_BASE_URL", "https://example.invalid/v1"),
        ("RSI_LOCAL_MODEL_NAME", "another-model"),
        ("LOCAL_MODEL_INFERENCE_VERIFIED", "false"),
        ("FREE_ONLY_BILLING_GUARD_CONFIRMED", "false"),
        ("LOCAL_MODEL_PROVIDER", "ollama"),
        ("AUTONOMOUS_RUN_SOURCE", "external"),
    ],
)
def test_refill_blocks_litert_lm_task_when_any_local_model_guard_fails(
    monkeypatch, tmp_path: Path, env_name: str, env_value: str
):
    task = _task("model-required-litert-blocked")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv(env_name, env_value)
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)

    assert report["added_ids"] == []
    assert report["skipped_catalog_model_required_ids"] == ["model-required-litert-blocked"]
    assert json.loads(output.read_text(encoding="utf-8"))["tasks"] == []


def test_refill_admits_model_required_task_only_with_exact_runner_local_gemma4_litert(
    monkeypatch, tmp_path: Path
):
    task = _task("model-required-litert-ready")
    queue, catalog, completed = _inputs(tmp_path, candidates=[task])
    monkeypatch.setattr(refill, "_deterministic_targets", lambda: {})
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    result = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["model-required-litert-ready"]
    assert report["skipped_catalog_model_required_ids"] == []
    assert [item["id"] for item in result["tasks"]] == ["model-required-litert-ready"]


def test_refill_allows_evidence_verified_recovery_only_resume_with_empty_goal_ledger(tmp_path: Path):
    task = _task("review-agent-events-task-id-validation-20261229")
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-30T01:36:22Z",
                        "resume_reviewed_at": "2026-12-30T01:50:25Z",
                        "resume_reviewed_evidence_status": "VERIFIED",
                        "resume_reviewed_repair_sha": "bd5223d5568b97d5bb4360c393c6711fc214744a",
                        "resume_reviewed_failure_run_id": 52631121163,
                        "resume_reviewed_pytest_run_id": 52657118860,
                        "resume_reviewed_rea_run_id": 52657599940,
                    },
                },
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output, resume_task_id=task["id"])

    assert report["resume_task_id"] == task["id"]
    assert [item["id"] for item in json.loads(output.read_text(encoding="utf-8"))["tasks"]] == [task["id"]]


def test_refill_replenishes_only_reviewed_eligible_tasks_within_cap(tmp_path: Path):
    unapproved = {**_task("task-unapproved"), "execution_approved": False}
    held = _task("task-held")
    completed_task = _task("task-completed")
    ready_one = _task("task-ready-one")
    ready_two = _task("task-ready-two")
    queue, catalog, completed = _inputs(
        tmp_path,
        candidates=[unapproved, held, completed_task, ready_one, ready_two],
    )
    state = json.loads(completed.read_text(encoding="utf-8"))
    state["completed"] = ["task-completed"]
    state["recovery_ai"]["tasks"]["task-held"] = {"held": True}
    completed.write_text(json.dumps(state), encoding="utf-8")
    queue_before = queue.read_bytes()
    catalog_before = catalog.read_bytes()
    state_before = completed.read_bytes()
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, completed, output)
    runtime = json.loads(output.read_text(encoding="utf-8"))

    assert report["added_ids"] == ["task-ready-one", "task-ready-two"]
    assert report["skipped_catalog_unapproved_ids"] == ["task-unapproved"]
    assert report["skipped_catalog_held_ids"] == ["task-held"]
    assert report["skipped_catalog_completed_ids"] == ["task-completed"]
    assert [task["id"] for task in runtime["tasks"]] == ["task-ready-one", "task-ready-two"]
    assert queue.read_bytes() == queue_before
    assert catalog.read_bytes() == catalog_before
    assert completed.read_bytes() == state_before



def test_refill_allows_exact_reviewed_goal_pending_resume_with_verified_evidence(tmp_path: Path):
    task = _task("render-client-service-readiness-deadline-timeout-20261231")
    task["allowed_paths"] = ["tests/test_render_client.py"]
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-31T00:58:57Z",
                        "resume_reviewed_at": "2026-12-31T01:13:47Z",
                        "resume_reviewed_evidence_status": "VERIFIED",
                        "resume_reviewed_repair_sha": "d5bfdc62b5183a23cf0212702c16c1668f5e38b5",
                        "resume_reviewed_failure_run_id": 52871747677,
                        "resume_reviewed_pytest_run_id": 52874724580,
                        "resume_reviewed_rea_run_id": 52875183982,
                    },
                },
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [{
                    "task_id": task["id"],
                    "status": "PENDING",
                    "execution_authorized": True,
                    "instruction": task["instruction"],
                    "allowed_paths": task["allowed_paths"],
                }],
            },
        },
    )
    output = tmp_path / "runtime.json"

    report = build_queue(queue, catalog, state, output, resume_task_id=task["id"])

    assert report["resume_task_id"] == task["id"]
    assert [item["id"] for item in json.loads(output.read_text(encoding="utf-8"))["tasks"]] == [task["id"]]


def test_refill_rejects_goal_pending_resume_without_verified_evidence(tmp_path: Path):
    task = _task("render-client-service-readiness-deadline-timeout-20261231")
    task["allowed_paths"] = ["tests/test_render_client.py"]
    queue, catalog, _ = _inputs(tmp_path, candidates=[task])
    state = _write(
        tmp_path / "state.json",
        {
            "version": 1,
            "completed": [],
            "recovery_ai": {
                "schema_version": 1,
                "tasks": {
                    task["id"]: {
                        "held": False,
                        "resume_requires_review": False,
                        "resumed_at": "2026-12-31T00:58:57Z",
                        "resume_reviewed_at": "2026-12-31T01:13:47Z",
                    },
                },
                "checkpoint": None,
            },
            "goal_autopilot": {
                "goal_id": "distributed-loop-main-goal-v1",
                "tasks": [{
                    "task_id": task["id"],
                    "status": "PENDING",
                    "execution_authorized": True,
                    "instruction": task["instruction"],
                    "allowed_paths": task["allowed_paths"],
                }],
            },
        },
    )
    output = tmp_path / "runtime.json"

    with pytest.raises(ValueError, match="goal_pending_requires_verified_recovery_evidence"):
        build_queue(queue, catalog, state, output, resume_task_id=task["id"])



def test_refill_deterministic_targets_include_exact_test_only_task():
    targets = _ORIGINAL_DETERMINISTIC_TARGETS()
    assert targets is not None
    assert targets["render-client-service-readiness-deadline-timeout-20261231"] == "tests/test_render_client.py"
