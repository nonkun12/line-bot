"""Fail-closed local-only chat client with an OpenAI-compatible call surface.

Only explicit loopback HTTP endpoints are accepted. Redirects, credentials,
remote hosts, retries, and cloud fallbacks are disabled.
"""
from __future__ import annotations

import atexit
import json
import os
import platform
from ipaddress import ip_address
from types import SimpleNamespace
from urllib import error, request
from urllib.parse import urlsplit


class LocalModelError(RuntimeError):
    pass


def _ollama_response_shape(data) -> str:
    """Describe response structure without logging model output or reasoning."""
    if not isinstance(data, dict):
        return f"ollama_response_type={type(data).__name__}"
    message = data.get("message")
    raw_keys = sorted(key for key in message if isinstance(key, str)) if isinstance(message, dict) else []
    message_keys = [
        "".join(char for char in key[:40] if char.isalnum() or char in "_.-")
        for key in raw_keys[:12]
    ]
    content = message.get("content") if isinstance(message, dict) else None
    thinking = message.get("thinking") if isinstance(message, dict) else None
    response = data.get("response")
    tool_calls = message.get("tool_calls") if isinstance(message, dict) else None
    done_reason = data.get("done_reason")
    safe_reason = (
        "".join(char for char in done_reason[:40] if char.isalnum() or char in "_.-")
        if isinstance(done_reason, str) else "invalid_or_missing"
    ) or "invalid_or_missing"
    return (
        f"ollama_message_keys={','.join(message_keys) or 'none'}"
        f":content_type={type(content).__name__}"
        f":content_chars={len(content) if isinstance(content, str) else -1}"
        f":thinking_chars={len(thinking) if isinstance(thinking, str) else -1}"
        f":response_chars={len(response) if isinstance(response, str) else -1}"
        f":tool_calls={len(tool_calls) if isinstance(tool_calls, list) else -1}"
        f":done={data.get('done') is True}"
        f":done_reason={safe_reason}"
    )


def _is_loopback(hostname: str) -> bool:
    if not hostname:
        return False
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


def _redirect_blocker():
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise LocalModelError("local_model_redirect_blocked")
    return NoRedirect()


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
        reasoning_effort: str | None = None,
        include_reasoning: bool | None = None,
        response_format: dict | None = None,
        **_ignored,
    ):
        if model != self._client.model:
            raise LocalModelError("local_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise LocalModelError("local_model_messages_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise LocalModelError("local_model_token_limit_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise LocalModelError("local_model_temperature_invalid")

        if response_format is not None and not isinstance(response_format, dict):
            raise LocalModelError("local_model_response_format_invalid")
        if self._client.protocol == "ollama":
            url = self._client.base_url + "/api/chat"
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": float(temperature), "num_predict": token_limit},
            }
            # LFM3 may return an empty content field with reasoning-only output
            # when thinking is enabled. Default to final-answer-only for the
            # OpenAI-compatible surface; callers must explicitly opt in.
            payload["think"] = include_reasoning is True
            if response_format is not None:
                format_type = response_format.get("type")
                if format_type == "json_object":
                    # OpenAI-style JSON mode maps to Ollama's documented
                    # format="json" value; it does not grant schema validation.
                    payload["format"] = "json"
                elif format_type == "json_schema":
                    schema_wrapper = response_format.get("json_schema")
                    schema = schema_wrapper.get("schema") if isinstance(schema_wrapper, dict) else None
                    if not isinstance(schema, dict):
                        raise LocalModelError("local_model_response_schema_invalid")
                    payload["format"] = schema
                else:
                    raise LocalModelError("local_model_response_format_unsupported")
        else:
            url = self._client.base_url + "/chat/completions"
            payload = {
                "model": model,
                "messages": messages,
                "temperature": float(temperature),
                "max_tokens": token_limit,
                "stream": False,
            }
            if response_format is not None:
                payload["response_format"] = response_format

        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        req = request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self._client.opener.open(req, timeout=self._client.timeout) as response:
                raw = response.read(2_000_001)
        except LocalModelError:
            raise
        except error.HTTPError as exc:
            raise LocalModelError(f"local_model_http_{exc.code}") from None
        except Exception as exc:
            raise LocalModelError(f"local_model_request_{type(exc).__name__}") from None
        if len(raw) > 2_000_000:
            raise LocalModelError("local_model_response_too_large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise LocalModelError("local_model_response_invalid_json") from None

        finish_reason = None
        if self._client.protocol == "ollama":
            content = data.get("message", {}).get("content") if isinstance(data, dict) else None
            if isinstance(data, dict) and data.get("done") is True:
                reason = data.get("done_reason")
                finish_reason = reason if isinstance(reason, str) and reason else None
        else:
            try:
                choice = data["choices"][0]
                content = choice["message"]["content"]
                finish_reason = choice.get("finish_reason")
            except (KeyError, IndexError, TypeError):
                content = None
        if not isinstance(content, str) or not content.strip():
            detail = (
                f":{_ollama_response_shape(data)}"
                if self._client.protocol == "ollama" else ""
            )
            raise LocalModelError(f"local_model_response_content_missing{detail}")
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=finish_reason,
            )]
        )


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class LocalModelClient:
    def __init__(self, base_url: str, model: str, protocol: str, timeout: float = 60.0):
        parsed = urlsplit(base_url)
        try:
            port = parsed.port
        except ValueError:
            raise LocalModelError("local_model_endpoint_port_invalid") from None
        if port == 0:
            raise LocalModelError("local_model_endpoint_port_invalid")
        if model == "qwen2.5vl:7b" and (
            platform.system() != "Darwin"
            or os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"
            or os.environ.get("AUTONOMOUS_RUN_SOURCE", "").strip().lower() != "mac-local"
        ):
            raise LocalModelError("qwen25vl_requires_mac_local_host")
        if (
            parsed.scheme != "http"
            or not _is_loopback(parsed.hostname or "")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not model
            or protocol not in {"ollama", "openai-compatible"}
        ):
            raise LocalModelError("local_model_endpoint_not_allowed")
        if any(part == ".." for part in parsed.path.split("/")):
            raise LocalModelError("local_model_endpoint_path_invalid")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise LocalModelError("local_model_timeout_invalid")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.protocol = protocol
        self.timeout = float(timeout)
        self.opener = request.build_opener(request.ProxyHandler({}), _redirect_blocker())
        self.chat = _Chat(self)
        self._unload_result: bool | None = None
        # Release supported Qwen task models after the guarded worker exits.
        if self.protocol == "ollama" and self.model in {"qwen3:14b", "qwen2.5vl:7b"}:
            atexit.register(self.unload)

    def unload(self) -> bool:
        """Ask the local Ollama daemon to release this model; never mask task results."""
        if self.protocol != "ollama" or self.model not in {"qwen3:14b", "qwen2.5vl:7b"}:
            return False
        if self._unload_result is not None:
            return self._unload_result
        payload = json.dumps(
            {"model": self.model, "keep_alive": 0},
            separators=(",", ":"),
        ).encode("utf-8")
        req = request.Request(
            self.base_url + "/api/generate",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self.opener.open(req, timeout=5.0) as response:
                response.read(1024)
            self._unload_result = True
            return True
        except Exception:
            # Shutdown cleanup is best-effort. Do not leak URLs, prompts, or
            # exception details, and do not turn a successful Loop task into failure.
            self._unload_result = False
            return False


def create_local_model_client_from_env():
    base_url = os.environ.get("RSI_LOCAL_MODEL_BASE_URL", "").strip()
    model = os.environ.get("RSI_LOCAL_MODEL_NAME", "").strip()
    protocol = os.environ.get("RSI_LOCAL_MODEL_PROTOCOL", "").strip().lower()
    source = os.environ.get("AUTONOMOUS_RUN_SOURCE", "").strip().lower()
    provider = os.environ.get("RSI_MODEL_PROVIDER", "").strip().lower()
    if source == "mac-local":
        reviewer_models = {"qwen2.5vl:7b", "lfm3:1.7b-qad-q4_0"}
        if (
            base_url != "http://127.0.0.1:11434"
            or protocol != "ollama"
            or model not in reviewer_models
        ):
            raise LocalModelError("mac_local_reviewer_configuration_not_allowed")
        if provider in {"ollama", "opencode-ollama"}:
            task_model = os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", "").strip()
            if (task_model, model) not in {
                ("qwen2.5vl:7b", "lfm3:1.7b-qad-q4_0"),
                ("lfm3:1.7b-qad-q4_0", "qwen2.5vl:7b"),
            }:
                raise LocalModelError("mac_local_reviewer_pair_not_allowed")
    if not base_url or not model or not protocol:
        raise LocalModelError("local_model_configuration_missing")
    try:
        timeout = float(os.environ.get("RSI_LOCAL_MODEL_TIMEOUT", "60"))
    except ValueError:
        raise LocalModelError("local_model_timeout_invalid") from None
    return LocalModelClient(base_url, model, protocol, timeout)
