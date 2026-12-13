"""Authenticated HTTPS client for an iPhone-hosted Ollama-compatible OnDevice server.

This client is intentionally opt-in and Mac-local only. TLS certificate
verification remains enabled; an exported CA certificate may be supplied via
RSI_IPHONE_TLS_CA_FILE. It never falls back to another provider.
"""
from __future__ import annotations

import json
import os
import ssl
from ipaddress import ip_address
from types import SimpleNamespace
from urllib import error, request
from urllib.parse import urlsplit


class IPhoneModelError(RuntimeError):
    pass


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise IPhoneModelError("iphone_model_redirect_blocked")


class _Completions:
    def __init__(self, client):
        self._client = client

    def create(
        self, *, model: str, messages: list[dict[str, str]],
        temperature: float = 0.0, max_completion_tokens: int = 1024,
        max_tokens: int | None = None, response_format: dict | None = None,
        **_ignored,
    ):
        if model != self._client.model:
            raise IPhoneModelError("iphone_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise IPhoneModelError("iphone_model_messages_invalid")
        limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 4096:
            raise IPhoneModelError("iphone_model_token_limit_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise IPhoneModelError("iphone_model_temperature_invalid")
        payload = {
            "model": model, "messages": messages, "stream": False,
            "options": {"temperature": float(temperature), "num_predict": limit},
        }
        if response_format is not None:
            if response_format.get("type") == "json_object":
                payload["format"] = "json"
            elif response_format.get("type") == "json_schema":
                wrapper = response_format.get("json_schema")
                schema = wrapper.get("schema") if isinstance(wrapper, dict) else None
                if not isinstance(schema, dict):
                    raise IPhoneModelError("iphone_model_response_schema_invalid")
                payload["format"] = schema
            else:
                raise IPhoneModelError("iphone_model_response_format_unsupported")
        req = request.Request(
            self._client.base_url + "/api/chat",
            data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer " + self._client.api_key,
            },
        )
        try:
            with self._client.opener.open(req, timeout=self._client.timeout) as response:
                raw = response.read(1_000_001)
        except IPhoneModelError:
            raise
        except error.HTTPError as exc:
            raise IPhoneModelError(f"iphone_model_http_{exc.code}") from None
        except Exception as exc:
            raise IPhoneModelError(f"iphone_model_request_{type(exc).__name__}") from None
        if len(raw) > 1_000_000:
            raise IPhoneModelError("iphone_model_response_too_large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise IPhoneModelError("iphone_model_response_invalid_json") from None
        message = data.get("message") if isinstance(data, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise IPhoneModelError("iphone_model_response_content_missing")
        reason = data.get("done_reason") if data.get("done") is True else None
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=content),
            finish_reason=reason if isinstance(reason, str) else None,
        )])


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class IPhoneOnDeviceModelClient:
    def __init__(self, base_url: str, model: str, api_key: str, timeout: float = 45.0, ca_file: str = ""):
        parsed = urlsplit(base_url)
        try:
            host_ip = ip_address(parsed.hostname or "")
            port = parsed.port
        except ValueError:
            raise IPhoneModelError("iphone_model_endpoint_invalid") from None
        if (
            parsed.scheme != "https" or not host_ip.is_private or host_ip.is_loopback or port == 0
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")
            or not model or not api_key or len(api_key) > 4096
        ):
            raise IPhoneModelError("iphone_model_endpoint_not_allowed")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise IPhoneModelError("iphone_model_timeout_invalid")
        try:
            context = ssl.create_default_context(cafile=ca_file or None)
        except (OSError, ssl.SSLError):
            raise IPhoneModelError("iphone_model_ca_configuration_invalid") from None
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = float(timeout)
        self.opener = request.build_opener(
            request.ProxyHandler({}), request.HTTPSHandler(context=context), _NoRedirect()
        )
        self.chat = _Chat(self)


def create_iphone_model_client_from_env():
    base_url = os.environ.get("RSI_IPHONE_MODEL_BASE_URL", "").strip()
    model = os.environ.get("RSI_IPHONE_MODEL_NAME", "qwen3-4b").strip()
    api_key = os.environ.get("ONDEVICE_KEY", "").strip()
    ca_file = os.environ.get("RSI_IPHONE_TLS_CA_FILE", "").strip()
    try:
        timeout = float(os.environ.get("RSI_IPHONE_MODEL_TIMEOUT", "45"))
    except ValueError:
        raise IPhoneModelError("iphone_model_timeout_invalid") from None
    if not base_url or not api_key:
        raise IPhoneModelError("iphone_model_configuration_missing")
    return IPhoneOnDeviceModelClient(base_url, model, api_key, timeout, ca_file)
