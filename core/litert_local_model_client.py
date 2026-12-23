"""Direct, CPU-only LiteRT-LM adapter for hosted runners.

No HTTP server, cloud endpoint, or API key is used. One Engine is loaded per
worker process and conversations are created per request.
"""
from __future__ import annotations

from types import SimpleNamespace


class LiteRTLocalModelError(RuntimeError):
    pass


class _Completions:
    def __init__(self, client):
        self._client = client

    def create(
        self, *, model, messages, temperature=0.0,
        max_completion_tokens=1024, max_tokens=None,
        response_format=None, **_ignored,
    ):
        if model != self._client.model:
            raise LiteRTLocalModelError("local_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise LiteRTLocalModelError("local_model_messages_invalid")
        limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 8192:
            raise LiteRTLocalModelError("local_model_token_limit_invalid")
        if response_format is not None:
            if not isinstance(response_format, dict) or response_format.get("type") != "json_object":
                raise LiteRTLocalModelError("local_model_response_format_unsupported")

        normalized = []
        for item in messages:
            if not isinstance(item, dict) or item.get("role") not in {"system", "user", "assistant"}:
                raise LiteRTLocalModelError("local_model_message_invalid")
            text = item.get("content")
            if not isinstance(text, str):
                raise LiteRTLocalModelError("local_model_message_invalid")
            normalized.append({
                "role": item["role"],
                "content": [{"type": "text", "text": text}],
            })
        if response_format is not None:
            normalized.insert(0, {
                "role": "system",
                "content": [{"type": "text", "text":
                    "Return exactly one valid JSON object and no Markdown or surrounding text."}],
            })
        if normalized[-1]["role"] != "user":
            raise LiteRTLocalModelError("local_model_last_message_must_be_user")

        try:
            with self._client.engine.create_conversation(
                messages=normalized[:-1],
                max_output_tokens=limit,
            ) as conversation:
                result = conversation.send_message(
                    normalized[-1]["content"][0]["text"]
                )
            parts = result.get("content", []) if isinstance(result, dict) else []
            answer = "".join(
                part.get("text", "") for part in parts
                if isinstance(part, dict) and part.get("type") == "text"
            )
        except Exception as exc:
            raise LiteRTLocalModelError(
                "litert_inference_" + type(exc).__name__.lower()
            ) from None
        if not isinstance(answer, str) or not answer.strip():
            raise LiteRTLocalModelError("local_model_response_content_missing")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=answer),
            finish_reason="stop",
        )])


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class LiteRTLocalModelClient:
    protocol = "litert-local"

    def __init__(self, model_path: str, model: str, timeout: float = 240.0):
        if not model_path or not model:
            raise LiteRTLocalModelError("local_model_configuration_missing")
        try:
            import litert_lm
            self.engine = litert_lm.Engine(
                model_path,
                backend=litert_lm.Backend.CPU(),
            )
        except Exception as exc:
            raise LiteRTLocalModelError(
                "litert_engine_init_" + type(exc).__name__.lower()
            ) from None
        self.model = model
        self.timeout = float(timeout)
        self.chat = _Chat(self)

    def close(self):
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()
