from core import line_development_runtime as runtime

TASK = "review-agent-events-task-id-validation-20261229"
TARGET = "tests/test_agent_events.py"
ANCHOR = "def test_payload_is_immutable_after_validation() -> None:\n"


def test_agent_events_plan_matches_real_newlines(tmp_path, monkeypatch) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / TARGET).write_text(ANCHOR + "    pass\n", encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(TARGET, TASK)

    assert error is None
    assert plan["no_change"] is False
    assert "\\n" not in plan["changes"][0]["new"]
