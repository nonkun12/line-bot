"""Fail-closed client for the iPhone OnDevice Ollama-compatible API.

This client is deliberately separate from LocalModelClient: it accepts only
the known USB/link-local iPhone endpoint, requires bearer authentication, and
keeps normal TLS certificate verification enabled.
"""
from __future__ import annotations

import json
import os
import ssl
from types import SimpleNamespace
from urllib import error, request
from urllib.parse import urlsplit

IPHONE_ONDEVICE_URL = "https://169.254.62.41:11434"
IPHONE_ONDEVICE_MODEL = "qwen3-4b"
_MAX_RESPONSE_BYTES = 2_000_000


class IPhoneModelError(RuntimeError):
    """Safe, non-secret-bearing iPhone model client error."""


def _redirect_blocker():
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise IPhoneModelError("iphone_model_redirect_blocked")
    return NoRedirect()


def _validate_endpoint(base_url: str) -> str:
    parsed = urlsplit(base_url)
    try:
        port = parsed.port
    except ValueError:
        raise IPhoneModelError("iphone_model_endpoint_invalid") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "169.254.62.41"
        or port != 11434
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise IPhoneModelError("iphone_model_endpoint_not_allowed")
    return IPHONE_ONDEVICE_URL


class _Completions:
    def __init__(self, client):
        self._client = client

    def create(
        self,
        *,
        model: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_completion_tokens: int = 1024,
        max_tokens: int | None = None,
        **_ignored,
    ):
        if model != self._client.model:
            raise IPhoneModelError("iphone_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise IPhoneModelError("iphone_model_messages_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise IPhoneModelError("iphone_model_token_limit_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise IPhoneModelError("iphone_model_temperature_invalid")

        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": float(temperature), "num_predict": token_limit},
            "think": False,
        }
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        req = request.Request(
            self._client.base_url + "/api/chat",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer " + self._client.api_key,
            },
        )
        try:
            with self._client.opener.open(req, timeout=self._client.timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except IPhoneModelError:
            raise
        except error.HTTPError as exc:
            raise IPhoneModelError(f"iphone_model_http_{exc.code}") from None
        except Exception as exc:
            # Never include exception text: urllib errors may contain request URLs.
            raise IPhoneModelError(f"iphone_model_request_{type(exc).__name__}") from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise IPhoneModelError("iphone_model_response_too_large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise IPhoneModelError("iphone_model_response_invalid_json") from None
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError):
            content = None
        if not isinstance(content, str) or not content.strip():
            raise IPhoneModelError("iphone_model_response_content_missing")
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=data.get("done_reason") if isinstance(data, dict) else None,
            )]
        )


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class IPhoneOnDeviceClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = IPHONE_ONDEVICE_URL,
        model: str = IPHONE_ONDEVICE_MODEL,
        timeout: float = 45.0,
        ca_bundle: str | None = None,
    ):
        self.base_url = _validate_endpoint(base_url)
        if not isinstance(api_key, str) or not api_key.strip():
            raise IPhoneModelError("iphone_model_api_key_missing")
        if model != IPHONE_ONDEVICE_MODEL:
            raise IPhoneModelError("iphone_model_name_not_allowed")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise IPhoneModelError("iphone_model_timeout_invalid")
        try:
            # Verification stays enabled. For a private/self-signed OnDevice
            # certificate, provide its trusted CA via RSI_IPHONE_CA_BUNDLE.
            context = ssl.create_default_context(cafile=ca_bundle or None)
        except (OSError, ssl.SSLError):
            raise IPhoneModelError("iphone_model_ca_bundle_invalid") from None
        self.model = model
        self.api_key = api_key.strip()
        self.timeout = float(timeout)
        self.opener = request.build_opener(
            request.ProxyHandler({}),
            _redirect_blocker(),
            request.HTTPSHandler(context=context),
        )
        self.chat = _Chat(self)


def create_iphone_model_client_from_env():
    api_key = os.environ.get("RSI_IPHONE_API_KEY", "")
    ca_bundle = os.environ.get("RSI_IPHONE_CA_BUNDLE") or None
    model = os.environ.get("RSI_IPHONE_MODEL", IPHONE_ONDEVICE_MODEL)
    try:
        timeout = float(os.environ.get("RSI_IPHONE_TIMEOUT", "45"))
    except ValueError:
        raise IPhoneModelError("iphone_model_timeout_invalid") from None
    return IPhoneOnDeviceClient(
        api_key,
        model=model,
        timeout=timeout,
        ca_bundle=ca_bundle,
    )
