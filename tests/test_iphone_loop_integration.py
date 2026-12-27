from types import SimpleNamespace

from core import line_development_runtime as runtime
from core.multi_agent import AgentRole, AgentTask


class FakeClient:
    def __init__(self, model, contents):
        self.model = model
        self.contents = list(contents)
        self.calls = []

        def create(**kwargs):
            self.calls.append(kwargs)
            content = self.contents.pop(0) if self.contents else "extra response"
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason="stop",
                )]
            )

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def test_verified_iphone_advisory_is_separate_from_original_instruction(monkeypatch):
    state = runtime.DevelopmentState(
        client=FakeClient("gemma4-e2b", []),
        instruction="Implement the approved request exactly.",
        iphone_auxiliary_context="[extract_facts]\nAcceptance: add a regression test.",
    )
    executor = runtime.DevelopmentExecutor(state)
    captured = {}

    monkeypatch.setattr(runtime.worker, "repo_files", lambda: ["line_development.py"])

    def choose_file(client, instruction, files):
        captured["instruction"] = instruction
        return "line_development.py"

    monkeypatch.setattr(runtime.worker, "choose_file", choose_file)
    result = executor.execute(
        AgentTask("manager", AgentRole.MANAGER, "Select one safe implementation target.")
    )

    assert result.success
    assert state.instruction == "Implement the approved request exactly."
    assert "[extract_facts]" in captured["instruction"]
    assert "original request remains authoritative" in captured["instruction"]
    assert state.chosen == "line_development.py"
