from __future__ import annotations

import io
import json

import pytest

from core.openrouter_model_client import (
    FREE_MODEL,
    OpenRouterModelClient,
    OpenRouterModelError,
    create_openrouter_model_client_from_env,
    openrouter_provider_configured,
)


class _Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return self.body


class _Opener:
    def __init__(self, body: bytes):
        self.body = body
        self.request = None
        self.timeout = None

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        return _Response(self.body)


def test_openrouter_client_only_accepts_free_router():
    with pytest.raises(OpenRouterModelError, match="free_model_only"):
        OpenRouterModelClient("test-key", model="openai/gpt-4o")


def test_openrouter_client_sends_free_only_request_and_parses_content():
    client = OpenRouterModelClient("test-key")
    opener = _Opener(b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}')
    client.opener = opener

    result = client.chat.completions.create(
        model=FREE_MODEL,
        messages=[{"role": "user", "content": "Return JSON"}],
        response_format={"type": "json_object"},
    )

    assert result.choices[0].message.content == '{"ok":true}'
    payload = json.loads(opener.request.data.decode("utf-8"))
    assert payload["model"] == FREE_MODEL
    assert payload["provider"] == {"allow_fallbacks": False, "data_collection": "deny"}
    assert opener.request.get_header("Authorization") == "Bearer test-key"
    assert opener.timeout == 90


def test_openrouter_factory_requires_explicit_provider_and_free_model(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "openrouter")
    monkeypatch.setenv("RSI_OPENROUTER_MODEL", FREE_MODEL)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    assert openrouter_provider_configured()
    client = create_openrouter_model_client_from_env()
    assert client.model == FREE_MODEL

    monkeypatch.setenv("RSI_OPENROUTER_MODEL", "paid/model")
    assert not openrouter_provider_configured()
    with pytest.raises(OpenRouterModelError, match="free_model_not_selected"):
        create_openrouter_model_client_from_env()


def test_openrouter_factory_requires_api_key(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "openrouter")
    monkeypatch.setenv("RSI_OPENROUTER_MODEL", FREE_MODEL)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert not openrouter_provider_configured()
    with pytest.raises(OpenRouterModelError, match="api_key_missing"):
        create_openrouter_model_client_from_env()
