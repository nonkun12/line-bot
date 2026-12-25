from types import SimpleNamespace

import scripts.run_guarded_runtime as guarded_runtime


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=self.responses.pop(0))
            )]
        )


def test_guarded_ask_uses_bounded_json_completion_and_low_reasoning():
    completions = FakeCompletions(['{"file":"app.py"}'])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )

    result = guarded_runtime.guarded_ask(client, "json only", "pick a file")

    assert result == '{"file":"app.py"}'
    kwargs = completions.calls[0]
    assert kwargs["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["include_reasoning"] is False
    assert kwargs["response_format"] == {"type": "json_object"}


def test_guarded_ask_accepts_legacy_max_tokens_keyword():
    completions = FakeCompletions(['{"file":"app.py"}'])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    guarded_runtime.guarded_ask(client, "json only", "pick a file", max_tokens=900)

    assert completions.calls[0]["max_completion_tokens"] == 900


def test_guarded_ask_retries_empty_output_with_stricter_json_instruction():
    completions = FakeCompletions(["", '{"file":null}'])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )

    result = guarded_runtime.guarded_ask(client, "json only", "pick a file")

    assert result == '{"file":null}'
    assert len(completions.calls) == 2
    assert "single valid JSON object only" in completions.calls[1]["messages"][0]["content"]


def test_guarded_ask_accepts_large_japanese_plan_payload_without_local_truncation():
    old = "古い実装文字列" * 170
    new = "新しい実装文字列" * 225
    payload = '{"file":"app.py","changes":[{"file":"app.py","old":' + __import__("json").dumps(old, ensure_ascii=False) + ',"new":' + __import__("json").dumps(new, ensure_ascii=False) + "}]}"
    completions = FakeCompletions([payload])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    result = guarded_runtime.guarded_ask(client, "json only", "build a plan")

    assert result == payload
    assert len(old) == 1190
    assert len(new) == 1800
    assert completions.calls[0]["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS


def test_guarded_ask_reports_provider_finish_reason_on_invalid_json(capsys):
    class Choice:
        def __init__(self):
            self.message = SimpleNamespace(content="not json")
            self.finish_reason = "length"

    completions = SimpleNamespace(
        calls=[],
        create=lambda **kwargs: (completions.calls.append(kwargs) or SimpleNamespace(choices=[Choice()]))
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    try:
        guarded_runtime.guarded_ask(client, "json only", "build a plan")
    except ValueError:
        pass
    output = capsys.readouterr().out
    assert "finish_reason=length" in output


def test_augment_instruction_with_history_adds_only_recurring_untrusted_evidence(tmp_path):
    from core.self_improvement import ImprovementSignal
    from core.self_improvement_history import SelfImprovementHistory

    history_path = tmp_path / "self-improvement.jsonl"
    SelfImprovementHistory(history_path).append((
        ImprovementSignal("failure", "tests", "pytest timeout"),
        ImprovementSignal("failure", "tests", "pytest timeout"),
    ))

    result = guarded_runtime._augment_instruction_with_history("make one safe improvement", history_path)

    assert result.startswith("make one safe improvement")
    assert "UNTRUSTED historical self-improvement evidence" in result
    assert "pytest timeout" in result
    assert "count=2" in result
    assert len(result) <= guarded_runtime.worker.MAX_INSTRUCTION_LENGTH


def test_augment_instruction_with_history_preserves_instruction_when_no_recurring_pattern(tmp_path):
    from core.self_improvement import ImprovementSignal
    from core.self_improvement_history import SelfImprovementHistory

    history_path = tmp_path / "self-improvement.jsonl"
    SelfImprovementHistory(history_path).append((
        ImprovementSignal("failure", "tests", "single failure"),
    ))

    instruction = "make one safe improvement"
    assert guarded_runtime._augment_instruction_with_history(instruction, history_path) == instruction

def test_guarded_ask_text_omits_json_mode_and_keeps_token_bound():
    completions = FakeCompletions(["def test_generated():\\n    assert True\\n"])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    result = guarded_runtime.guarded_ask_text(
        client, "return Python source only", "generate a test", max_tokens=9000
    )

    assert result.startswith("def test_generated")
    kwargs = completions.calls[0]
    assert "response_format" not in kwargs
    assert kwargs["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["include_reasoning"] is False



def test_guarded_runtime_keeps_token_for_stop_checks_but_removes_it_before_task_execution(
    tmp_path, monkeypatch
):
    import os
    from core import emergency_stop, line_development_runtime
    from scripts import rea_control_tower_adapter

    monkeypatch.setenv("GITHUB_TOKEN", "trusted-read-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bounded-test-task")
    monkeypatch.setenv("DEV_INSTRUCTION", "Run one bounded test")
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(tmp_path / "summary.json"))
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "a" * 40)
    monkeypatch.setattr(rea_control_tower_adapter, "prepare_rea_evidence", lambda *args, **kwargs: {"gate": "PASS"})
    monkeypatch.setattr(rea_control_tower_adapter, "rea_evidence_is_valid_pass", lambda *args, **kwargs: True)
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda root: False)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: False)
    monkeypatch.setattr(guarded_runtime.runtime, "_provider_block_reason", lambda task_id: None)
    monkeypatch.setattr(
        guarded_runtime, "_verify_execution_approval",
        lambda *args: {"execution_authorized": True, "task_id": "bounded-test-task"},
    )
    monkeypatch.setattr(guarded_runtime, "_consume_execution_approval", lambda *args: {"gate": "PASS"})
    monkeypatch.setattr(guarded_runtime, "_augment_with_advisory_context", lambda instruction, context: instruction)
    monkeypatch.setattr(guarded_runtime, "_augment_instruction_with_history", lambda instruction, path: instruction)
    monkeypatch.setattr(guarded_runtime, "_augment_with_hermes_advice", lambda instruction, path: instruction)

    observed = {}
    monkeypatch.setattr(
        emergency_stop, "get_status",
        lambda repository, token: observed.update(repository=repository, token=token) or False,
    )

    def fake_execute(instruction, *, shared_stop_checker):
        assert "GITHUB_TOKEN" not in os.environ
        assert "GH_TOKEN" not in os.environ
        assert shared_stop_checker() is False
        return 0

    monkeypatch.setattr(line_development_runtime, "execute", fake_execute)

    assert guarded_runtime.main() == 0
    assert observed == {
        "repository": "nonkun12/line-bot",
        "token": "trusted-read-token",
    }
