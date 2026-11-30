import json
from pathlib import Path

import scripts.goal_runtime_bridge as bridge


def test_empty_authorized_queue_preserves_inflight_reconciliation_stop(
    tmp_path: Path, monkeypatch
):
    queue = tmp_path / "queue.json"
    catalog = tmp_path / "catalog.json"
    state = tmp_path / "state.json"
    results = tmp_path / "results.jsonl"
    stop = tmp_path / "stop"
    goal_output = tmp_path / "goal-output.json"

    queue.write_text(json.dumps({"version": 1, "tasks": []}), encoding="utf-8")
    catalog.write_text(json.dumps({"version": 1, "tasks": []}), encoding="utf-8")
    state.write_text(
        json.dumps(
            {
                "version": 1,
                "completed": [],
                "goal_autopilot": {
                    "goal_id": bridge.GOAL_ID,
                    "tasks": [
                        {"task_id": "still-running", "status": "IN_PROGRESS"}
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(
        bridge,
        "_record_preflight_rea",
        lambda path, expected_sha: {"gate": "PASS", "reason_code": None},
    )
    monkeypatch.setattr(
        bridge.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("an unresolved in-flight task must never launch a child")
        ),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "goal_runtime_bridge",
            "--catalog", str(catalog),
            "--state", str(state),
            "--results", str(results),
            "--stop-file", str(stop),
            "--goal-state-output", str(goal_output),
            "--max-tasks", "1",
        ],
    )

    # main() maps the reconciliation ValueError to the workflow's fail-closed
    # exit code 80, rather than the ordinary empty-queue sentinel 78.
    assert bridge.main() == 80
    assert not results.exists()
