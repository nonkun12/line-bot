from types import SimpleNamespace

import pytest

from core import line_development_runtime as runtime
from core.iphone_model_client import IPhoneModelError
from core.multi_agent import AgentRole, AgentTask
from scripts import line_development_worker_v2 as worker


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


def test_mac_local_qwen25vl_is_allowlisted_without_widening_distributed_loop(monkeypatch):
    import core.local_model_client as local_model_client

    monkeypatch.setattr(local_model_client.platform, "system", lambda: "Darwin")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "qwen2.5vl:7b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")

    client = worker.create_model_client_from_env()
    assert client.model == "qwen2.5vl:7b"
    assert runtime._provider_block_reason("") is None

    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "qwen2.5vl:7b")
    with pytest.raises(Exception, match="configuration_not_allowed"):
        worker.create_model_client_from_env()
    assert runtime._provider_block_reason("") == "distributed_loop_ollama_configuration_not_allowed"

    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    assert worker.create_model_client_from_env().model == "lfm3:1.7b-qad-q4_0"
    assert runtime._provider_block_reason("") is None


def test_iphone_runs_classification_fact_extraction_and_test_drafting(monkeypatch):
    mac = FakeClient("qwen3:14b", ["mac must not run"])
    iphone = FakeClient(
        "qwen3-4b",
        ["feature-request", "Explicit acceptance: add one regression test.", "1. Valid input passes\\n2. Invalid input is rejected"],
    )
    monkeypatch.setenv("RSI_IPHONE_AUXILIARY_ENABLED", "true")
    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        lambda: iphone,
    )

    result = runtime._optional_iphone_auxiliary_context("Add one focused regression test.", mac)

    assert "[classify]" in result
    assert "[extract_facts]" in result
    assert "[draft_test_cases]" in result
    assert len(iphone.calls) == 3
    assert sorted(call["max_tokens"] for call in iphone.calls) == [96, 192, 256]
    calls_by_prompt = {
        next(
            marker
            for marker in (
                "Classify the request",
                "Extract only explicit requirements",
                "Draft at most five concise",
            )
            if marker in call["messages"][1]["content"]
        ): call
        for call in iphone.calls
    }
    assert set(calls_by_prompt) == {
        "Classify the request",
        "Extract only explicit requirements",
        "Draft at most five concise",
    }
    assert all(call["model"] == "qwen3-4b" for call in iphone.calls)
    assert mac.calls == []


def test_iphone_unavailable_does_not_block_required_mac_runtime(monkeypatch, capsys):
    mac = FakeClient("qwen3:14b", ["mac"])
    monkeypatch.setenv("RSI_IPHONE_AUXILIARY_ENABLED", "true")

    def unavailable():
        raise IPhoneModelError("iphone_model_api_key_missing")

    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        unavailable,
    )

    assert runtime._optional_iphone_auxiliary_context("Continue the approved task.", mac) is None
    assert mac.calls == []
    assert "status=skipped" in capsys.readouterr().out


def test_iphone_auxiliary_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("RSI_IPHONE_AUXILIARY_ENABLED", raising=False)
    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        lambda: (_ for _ in ()).throw(AssertionError("iPhone must not be initialized")),
    )

    assert runtime._optional_iphone_auxiliary_context(
        "Continue the approved task.", FakeClient("qwen3:14b", ["mac"])
    ) is None


def test_manager_receives_advisory_separately_without_mutating_original_instruction(monkeypatch):
    state = runtime.DevelopmentState(
        client=FakeClient("qwen3:14b", []),
        instruction="Implement the approved request exactly.",
        iphone_auxiliary_context="[extract_facts]\\nAcceptance: add a regression test.",
    )
    executor = runtime.DevelopmentExecutor(state)
    captured = {}

    monkeypatch.setattr(worker, "repo_files", lambda: ["line_development.py"])

    def choose_file(client, instruction, files):
        captured["instruction"] = instruction
        return "line_development.py"

    monkeypatch.setattr(worker, "choose_file", choose_file)
    result = executor.execute(
        AgentTask("manager", AgentRole.MANAGER, "Select one safe implementation target.")
    )

    assert result.success
    assert state.instruction == "Implement the approved request exactly."
    assert "[extract_facts]" in captured["instruction"]
    assert "original request remains authoritative" in captured["instruction"]
    assert state.chosen == "line_development.py"
