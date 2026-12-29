import json

from scripts.should_continue_distributed_loop import decide


def _row(status="PASS", exit_code=0, *, recorded=True, allow_continue=True, failure_reason=None):
    row = {
        "task_id": "verified-task",
        "status": status,
        "exit_code": exit_code,
        "control_tower": {
            "recorded": recorded,
            "orchestration": {"allow_continue": allow_continue},
        },
    }
    if failure_reason:
        row["failure_reason"] = failure_reason
    return row


def _artifact(tmp_path, rows):
    path = tmp_path / "download" / "minimal-autonomous-loop.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path.parent


def test_continues_only_after_verified_pass(tmp_path):
    artifact = _artifact(tmp_path, [_row()])
    result = decide(artifact, "Distributed Loop (continuation_depth=1)", "success")
    assert result == {
        "continue": True,
        "reason": "verified_pass",
        "depth": 1,
        "next_depth": 2,
    }


def test_continues_beyond_four_cycles_when_verified_pass(tmp_path):
    artifact = _artifact(tmp_path, [_row()])
    result = decide(artifact, "Distributed Loop (continuation_depth=37)", "success")
    assert result["continue"] is True
    assert result["next_depth"] == 38


def test_stops_for_queue_empty_or_missing_task_evidence(tmp_path):
    assert decide(tmp_path, "Distributed Loop (continuation_depth=0)", "success")["reason"] == "task_evidence_missing"


def test_stops_when_synthetic_empty_queue_row_has_no_task_id(tmp_path):
    row = _row()
    row["task_id"] = ""
    row["task_count"] = 0
    artifact = _artifact(tmp_path, [row])
    result = decide(artifact, "Distributed Loop (continuation_depth=1)", "success")
    assert result["continue"] is False
    assert result["reason"] == "task_not_executed"


def test_stops_for_failed_or_blocked_task(tmp_path):
    artifact = _artifact(tmp_path, [_row("BLOCKED", 79)])
    assert decide(artifact, "Distributed Loop (continuation_depth=0)", "success")["reason"] == "task_not_pass"


def test_stops_when_control_tower_did_not_authorize_continuation(tmp_path):
    artifact = _artifact(tmp_path, [_row(allow_continue=False)])
    assert decide(artifact, "Distributed Loop (continuation_depth=0)", "success")["reason"] == "control_tower_denied_continue"


def test_stops_when_control_tower_evidence_missing(tmp_path):
    artifact = _artifact(tmp_path, [_row(recorded=False)])
    assert decide(artifact, "Distributed Loop (continuation_depth=0)", "success")["reason"] == "control_tower_evidence_missing"


def test_stops_when_source_workflow_failed_even_if_result_says_pass(tmp_path):
    artifact = _artifact(tmp_path, [_row()])
    assert decide(artifact, "Distributed Loop (continuation_depth=0)", "failure")["reason"] == "source_run_not_success"

def test_main_fails_closed_when_continuation_depth_is_missing(tmp_path, monkeypatch, capsys):
    import sys

    from scripts.should_continue_distributed_loop import main

    output = tmp_path / "nested" / "decision.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "should_continue_distributed_loop",
            "--artifact-dir",
            str(tmp_path),
            "--run-name",
            "Distributed Loop",
            "--conclusion",
            "success",
            "--output",
            str(output),
        ],
    )

    assert main() == 1
    expected = {"continue": False, "reason": "continuation_depth_missing"}
    assert json.loads(capsys.readouterr().out) == expected
    assert json.loads(output.read_text(encoding="utf-8")) == expected

def test_main_returns_success_and_writes_verified_continue_decision(tmp_path, monkeypatch, capsys):
    import sys

    from scripts.should_continue_distributed_loop import main

    artifact = _artifact(tmp_path, [_row()])
    output = tmp_path / "nested" / "decision.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "should_continue_distributed_loop",
            "--artifact-dir",
            str(artifact),
            "--run-name",
            "Distributed Loop (continuation_depth=1)",
            "--conclusion",
            "success",
            "--output",
            str(output),
        ],
    )

    expected = {
        "continue": True,
        "reason": "verified_pass",
        "depth": 1,
        "next_depth": 2,
    }
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert json.loads(output.read_text(encoding="utf-8")) == expected

