"""Explicit free-tier OpenRouter client for the autonomous development runtime.

Only the OpenRouter free-model router is accepted. No paid model IDs, retries,
redirects, or provider fallback are allowed by this adapter.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from urllib import error, request


class OpenRouterModelError(RuntimeError):
    pass


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
FREE_MODEL = "openrouter/free"
MAX_TIMEOUT = 120


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OpenRouterModelError("openrouter_redirect_blocked")


class _Completions:
    def __init__(self, client):
        self._client = client

    def create(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        max_completion_tokens: int = 1024,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        **_ignored,
    ):
        if model != FREE_MODEL or model != self._client.model:
            raise OpenRouterModelError("openrouter_free_model_only")
        if not isinstance(messages, list) or not messages:
            raise OpenRouterModelError("openrouter_messages_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise OpenRouterModelError("openrouter_token_limit_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise OpenRouterModelError("openrouter_temperature_invalid")
        payload = {
            "model": FREE_MODEL,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": token_limit,
            "stream": False,
            "provider": {"allow_fallbacks": False, "data_collection": "deny"},
        }
        if response_format is not None:
            if not isinstance(response_format, dict):
                raise OpenRouterModelError("openrouter_response_format_invalid")
            payload["response_format"] = response_format
        req = request.Request(
            ENDPOINT,
            data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._client.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "HTTP-Referer": "https://github.com/nonkun12/line-bot",
                "X-Title": "line-bot autonomous loop",
            },
        )
        try:
            with self._client.opener.open(req, timeout=self._client.timeout) as response:
                raw = response.read(2_000_001)
        except OpenRouterModelError:
            raise
        except error.HTTPError as exc:
            raise OpenRouterModelError(f"openrouter_http_{exc.code}") from None
        except Exception as exc:
            raise OpenRouterModelError(f"openrouter_request_{type(exc).__name__}") from None
        if len(raw) > 2_000_000:
            raise OpenRouterModelError("openrouter_response_too_large")
        try:
            data = json.loads(raw.decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise OpenRouterModelError("openrouter_response_invalid") from None
        if not isinstance(content, str) or not content.strip():
            raise OpenRouterModelError("openrouter_response_content_missing")
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")]
        )


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class OpenRouterModelClient:
    def __init__(self, api_key: str, model: str = FREE_MODEL, timeout: float = 90):
        if not isinstance(api_key, str) or not api_key.strip():
            raise OpenRouterModelError("openrouter_api_key_missing")
        if model != FREE_MODEL:
            raise OpenRouterModelError("openrouter_free_model_only")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= MAX_TIMEOUT:
            raise OpenRouterModelError("openrouter_timeout_invalid")
        self.api_key = api_key.strip()
        self.model = model
        self.timeout = float(timeout)
        self.opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())
        self.chat = _Chat(self)


def create_openrouter_model_client_from_env():
    provider = os.environ.get("RSI_MODEL_PROVIDER", "").strip().lower()
    model = os.environ.get("RSI_OPENROUTER_MODEL", "").strip()
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if provider != "openrouter":
        raise OpenRouterModelError("openrouter_provider_not_selected")
    if model != FREE_MODEL:
        raise OpenRouterModelError("openrouter_free_model_not_selected")
    try:
        timeout = float(os.environ.get("RSI_OPENROUTER_TIMEOUT", "90"))
    except ValueError:
        raise OpenRouterModelError("openrouter_timeout_invalid") from None
    return OpenRouterModelClient(api_key=api_key, model=model, timeout=timeout)


def openrouter_provider_configured() -> bool:
    return (
        os.environ.get("RSI_MODEL_PROVIDER", "").strip().lower() == "openrouter"
        and os.environ.get("RSI_OPENROUTER_MODEL", "").strip() == FREE_MODEL
        and bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
    )
