from types import SimpleNamespace

import pytest

from core import line_development_runtime as runtime
from core.iphone_model_client import IPhoneModelError
from scripts import line_development_worker_v2 as worker


class FakeClient:
    def __init__(self, model, content):
        self.model = model
        self.calls = []

        def create(**kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason="stop",
                )]
            )

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def test_mac_local_qwen14b_is_allowlisted_without_widening_distributed_loop(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "qwen3:14b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")

    client = worker.create_model_client_from_env()
    assert client.model == "qwen3:14b"
    assert runtime._provider_block_reason("") == "mac_local_ollama_configuration_not_allowed"

    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    assert runtime._provider_block_reason("") is None

    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    with pytest.raises(Exception, match="configuration_not_allowed"):
        worker.create_model_client_from_env()
    assert runtime._provider_block_reason("") == "distributed_loop_ollama_configuration_not_allowed"


def test_iphone_instruction_summary_runs_only_when_explicitly_enabled(monkeypatch):
    mac = FakeClient("qwen3:14b", "mac must not be called")
    iphone = FakeClient("qwen3-4b", "• Keep the request bounded")
    monkeypatch.setenv("RSI_IPHONE_AUXILIARY_ENABLED", "true")
    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        lambda: iphone,
    )

    result = runtime._optional_iphone_instruction_summary("Add one focused regression test.", mac)

    assert result == "• Keep the request bounded"
    assert len(iphone.calls) == 1
    assert iphone.calls[0]["model"] == "qwen3-4b"
    assert iphone.calls[0]["max_tokens"] == 256
    assert mac.calls == []


def test_iphone_unavailable_does_not_block_required_mac_runtime(monkeypatch, capsys):
    mac = FakeClient("qwen3:14b", "mac")
    monkeypatch.setenv("RSI_IPHONE_AUXILIARY_ENABLED", "true")

    def unavailable():
        raise IPhoneModelError("iphone_model_api_key_missing")

    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        unavailable,
    )

    assert runtime._optional_iphone_instruction_summary("Continue the approved task.", mac) is None
    assert mac.calls == []
    assert "status=skipped" in capsys.readouterr().out


def test_iphone_auxiliary_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("RSI_IPHONE_AUXILIARY_ENABLED", raising=False)
    monkeypatch.setattr(
        "core.iphone_model_client.create_iphone_model_client_from_env",
        lambda: (_ for _ in ()).throw(AssertionError("iPhone must not be initialized")),
    )

    assert runtime._optional_iphone_instruction_summary(
        "Continue the approved task.", FakeClient("qwen3:14b", "mac")
    ) is None
