"""Tests for the direct LiteRT-LM Python adapter."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from core.litert_local_model_client import LiteRTLocalModelClient, LiteRTLocalModelError


def test_engine_uses_v021_cpu_backend_and_conversation_api(monkeypatch):
    captured = {}

    class FakeConversation:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def send_message(self, prompt):
            captured["prompt"] = prompt
            return {"content": [{"type": "text", "text": "LOCAL_MODEL_OK"}]}

    class FakeEngine:
        def __init__(self, model_path, *, backend):
            captured["model_path"] = model_path
            captured["backend"] = backend
        def create_conversation(self, *, messages, max_output_tokens):
            captured["messages"] = messages
            captured["max_output_tokens"] = max_output_tokens
            return FakeConversation()
        def close(self):
            captured["closed"] = True

    class CPU:
        pass

    fake_module = SimpleNamespace(Engine=FakeEngine, Backend=SimpleNamespace(CPU=CPU))
    monkeypatch.setitem(sys.modules, "litert_lm", fake_module)

    client = LiteRTLocalModelClient("/tmp/gemma.litertlm", "gemma4-e2b-32k")
    response = client.chat.completions.create(
        model=client.model,
        messages=[
            {"role": "system", "content": "Reply exactly with LOCAL_MODEL_OK."},
            {"role": "user", "content": "Smoke test."},
        ],
        max_completion_tokens=16,
    )

    assert isinstance(captured["backend"], CPU)
    assert captured["model_path"] == "/tmp/gemma.litertlm"
    assert captured["messages"][0]["role"] == "system"
    assert captured["prompt"] == "Smoke test."
    assert captured["max_output_tokens"] == 16
    assert response.choices[0].message.content == "LOCAL_MODEL_OK"
    client.close()
    assert captured["closed"] is True


def test_rejects_non_text_message(monkeypatch):
    class CPU:
        pass
    class FakeEngine:
        def __init__(self, *_args, **_kwargs):
            pass
    monkeypatch.setitem(sys.modules, "litert_lm", SimpleNamespace(
        Engine=FakeEngine, Backend=SimpleNamespace(CPU=CPU)
    ))
    client = LiteRTLocalModelClient("/tmp/gemma.litertlm", "gemma4-e2b-32k")
    with pytest.raises(LiteRTLocalModelError, match="local_model_message_invalid"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": [{"type": "text", "text": "bad"}]}],
        )
