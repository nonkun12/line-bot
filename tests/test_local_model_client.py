"""Security and behavior tests for the local-only model adapter."""
from __future__ import annotations

import json
from io import BytesIO

import pytest

from core.local_model_client import LocalModelClient, LocalModelError


@pytest.mark.parametrize("url", [
    "https://api.example.com",
    "http://192.0.2.1:11434",
    "http://127.0.0.1:11434?token=secret",
    "http://user:pass@127.0.0.1:11434",
    "http://127.0.0.1/../remote",
    "http://localhost:11434",
    "http://127.0.0.1:99999",
])
def test_remote_or_ambiguous_endpoint_is_rejected(url):
    with pytest.raises(LocalModelError):
        LocalModelClient(url, "local-model", "ollama")


def test_only_explicit_supported_protocols_are_allowed():
    with pytest.raises(LocalModelError):
        LocalModelClient("http://127.0.0.1:11434", "local-model", "cloud")


def test_ollama_payload_and_response_are_adapted(monkeypatch):
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({"message": {"content": "local answer"}}).encode()

    class Opener:
        def open(self, req, timeout):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data)
            captured["timeout"] = timeout
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "hello"}],
        max_completion_tokens=123,
    )

    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured["payload"]["options"]["num_predict"] == 123
    assert captured["payload"]["think"] is False
    assert response.choices[0].message.content == "local answer"


def test_ollama_can_disable_thinking_for_final_answer_only(monkeypatch):
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"role": "assistant", "content": '{"status":"ok"}', "thinking": ""},
                "done": True,
                "done_reason": "stop",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            captured["payload"] = json.loads(req.data)
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "json"}],
        include_reasoning=False,
    )

    assert captured["payload"]["think"] is False
    assert response.choices[0].message.content == '{"status":"ok"}'


def test_ollama_thinking_only_response_is_rejected():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"role": "assistant", "content": "", "thinking": "internal reasoning"},
                "done": True,
                "done_reason": "length",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            return Response()

    client.opener = Opener()
    with pytest.raises(LocalModelError, match="response_content_missing"):
        client.chat.completions.create(
            model="lfm3:local",
            messages=[{"role": "user", "content": "json"}],
        )


def test_openai_compatible_loopback_payload_is_adapted():
    client = LocalModelClient("http://[::1]:8083/v1", "bonsai-local", "openai-compatible")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return b'{"choices":[{"message":{"content":"bonsai answer"}}]}'

    class Opener:
        def open(self, req, timeout):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data)
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="bonsai-local",
        messages=[{"role": "user", "content": "hello"}],
        max_completion_tokens=64,
        reasoning_effort="low",
        include_reasoning=False,
    )

    assert captured["url"] == "http://[::1]:8083/v1/chat/completions"
    assert captured["payload"]["max_tokens"] == 64
    assert response.choices[0].message.content == "bonsai answer"


def test_model_mismatch_is_rejected_before_request():
    client = LocalModelClient("http://127.0.0.1:11434", "model-a", "ollama")

    with pytest.raises(LocalModelError, match="model_name_mismatch"):
        client.chat.completions.create(
            model="model-b",
            messages=[{"role": "user", "content": "hello"}],
        )


def test_redirects_are_disabled():
    client = LocalModelClient("http://127.0.0.1:11434", "model-a", "ollama")
    handler = next(h for h in client.opener.handlers if h.__class__.__name__ == "NoRedirect")

    with pytest.raises(LocalModelError, match="redirect_blocked"):
        handler.redirect_request(None, None, 302, "Found", {}, "https://example.com")



def test_environment_proxy_is_disabled_for_local_model_requests(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://203.0.113.10:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://203.0.113.10:8080")
    client = LocalModelClient("http://127.0.0.1:11434", "model-a", "ollama")

    proxy_handlers = [
        handler for handler in client.opener.handlers
        if handler.__class__.__name__ == "ProxyHandler"
    ]
    # urllib omits the empty ProxyHandler entirely, so environment proxy
    # variables cannot be consulted by this opener.
    assert proxy_handlers == []


def test_ipv6_loopback_is_allowed_without_hostname_resolution():
    client = LocalModelClient("http://[::1]:11434", "model-a", "ollama")

    assert client.base_url == "http://[::1]:11434"


def test_ollama_json_schema_response_format_is_passed_as_format(monkeypatch):
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({"message": {"content": '{"ok":true}'}}).encode()

    class Opener:
        def open(self, req, timeout):
            captured["payload"] = json.loads(req.data)
            return Response()

    client.opener = Opener()
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "json"}],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "smoke", "strict": True, "schema": schema},
        },
    )

    assert captured["payload"]["format"] == schema
    assert response.choices[0].message.content == '{"ok":true}'


def test_ollama_json_object_response_format_maps_to_json_mode():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({"message": {"content": '{"ok":true}'}}).encode()

    class Opener:
        def open(self, req, timeout):
            captured["payload"] = json.loads(req.data)
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "Return JSON"}],
        response_format={"type": "json_object"},
    )

    assert captured["payload"]["format"] == "json"
    assert response.choices[0].message.content == '{"ok":true}'


def test_ollama_rejects_unrecognized_structured_response_format():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    with pytest.raises(LocalModelError, match="response_format_unsupported"):
        client.chat.completions.create(
            model="lfm3:local",
            messages=[{"role": "user", "content": "json"}],
            response_format={"type": "xml"},
        )



def test_ollama_completion_preserves_done_reason_for_independent_review():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"content": "VERDICT: PASS\nNo material findings."},
                "done": True,
                "done_reason": "stop",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "review"}],
    )

    assert response.choices[0].finish_reason == "stop"


def test_ollama_incomplete_completion_has_no_success_finish_reason():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"content": "VERDICT: PASS\nNo material findings."},
                "done": False,
                "done_reason": "length",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "review"}],
    )

    assert response.choices[0].finish_reason is None


def test_ollama_thinking_is_opt_in_only():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({"message": {"content": "final answer"}}).encode()

    class Opener:
        def open(self, req, timeout):
            captured["payload"] = json.loads(req.data)
            return Response()

    client.opener = Opener()
    client.chat.completions.create(
        model="lfm3:local",
        messages=[{"role": "user", "content": "hello"}],
        include_reasoning=True,
    )
    assert captured["payload"]["think"] is True


def test_ollama_empty_content_reports_response_shape_without_output_values():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"role": "assistant", "content": "", "thinking": "private reasoning text"},
                "done": True,
                "done_reason": "stop",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            return Response()

    client.opener = Opener()
    with pytest.raises(LocalModelError) as caught:
        client.chat.completions.create(
            model="lfm3:local",
            messages=[{"role": "user", "content": "generate a test"}],
        )

    message = str(caught.value)
    assert "local_model_response_content_missing" in message
    assert "ollama_message_keys=content,role,thinking" in message
    assert "content_chars=0" in message
    assert "thinking_chars=22" in message
    assert "done=True" in message
    assert "done_reason=stop" in message
    assert "private reasoning text" not in message


def test_ollama_non_object_response_reports_only_response_type():
    client = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return b'[]'

    class Opener:
        def open(self, req, timeout):
            return Response()

    client.opener = Opener()
    with pytest.raises(LocalModelError, match="ollama_response_type=list"):
        client.chat.completions.create(
            model="lfm3:local",
            messages=[{"role": "user", "content": "generate a test"}],
        )



def test_qwen14b_unload_requests_keep_alive_zero_only_for_local_ollama():
    client = LocalModelClient("http://127.0.0.1:11434", "qwen3:14b", "ollama")
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, limit):
            captured["read_limit"] = limit
            return b'{"done":true}'

    class Opener:
        def open(self, req, timeout):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data)
            captured["timeout"] = timeout
            return Response()

    client.opener = Opener()
    assert client.unload() is True
    assert captured["url"] == "http://127.0.0.1:11434/api/generate"
    assert captured["payload"] == {"model": "qwen3:14b", "keep_alive": 0}
    assert captured["timeout"] == 5.0
    assert client.unload() is True


def test_unload_is_not_available_for_other_models_or_protocols():
    lfm = LocalModelClient("http://127.0.0.1:11434", "lfm3:local", "ollama")
    compatible = LocalModelClient("http://127.0.0.1:11434", "qwen3:14b", "openai-compatible")
    assert lfm.unload() is False
    assert compatible.unload() is False


def test_qwen14b_unload_failure_is_best_effort_and_secret_safe():
    client = LocalModelClient("http://127.0.0.1:11434", "qwen3:14b", "ollama")

    class Opener:
        def open(self, _req, timeout):
            raise OSError("sensitive diagnostic")

    client.opener = Opener()
    assert client.unload() is False
    assert client.unload() is False


@pytest.mark.parametrize("timeout", [1, 60, 120, 240, 240.0])
def test_local_model_timeout_accepts_values_through_240_seconds(timeout):
    client = LocalModelClient(
        "http://127.0.0.1:11434",
        "lfm3:local",
        "ollama",
        timeout=timeout,
    )

    assert client.timeout == float(timeout)


@pytest.mark.parametrize("timeout", [0, -1, 240.1, 241, True, False, "240", float("inf"), float("nan")])
def test_local_model_timeout_rejects_values_outside_finite_1_to_240_seconds(timeout):
    with pytest.raises(LocalModelError, match="local_model_timeout_invalid"):
        LocalModelClient(
            "http://127.0.0.1:11434",
            "lfm3:local",
            "ollama",
            timeout=timeout,
        )


def test_local_model_client_reads_240_second_timeout_from_environment(monkeypatch):
    from core.local_model_client import create_local_model_client_from_env

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("RSI_LOCAL_MODEL_TIMEOUT", "240")

    client = create_local_model_client_from_env()

    assert client.timeout == 240.0\n

def test_gemma4_e2b_environment_selects_loopback_litert_endpoint(monkeypatch):
    from core.local_model_client import create_local_model_client_from_env

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
    monkeypatch.setenv("RSI_LOCAL_MODEL_TIMEOUT", "240")

    client = create_local_model_client_from_env()

    assert client.base_url == "http://127.0.0.1:9379/v1"
    assert client.model == "gemma4-e2b"
    assert client.protocol == "openai-compatible"
    assert client.timeout == 240.0


def test_gemma4_e2b_request_uses_exact_model_and_openai_compatible_route(monkeypatch):
    from core.local_model_client import create_local_model_client_from_env

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")

    client = create_local_model_client_from_env()
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return b'{"choices":[{"message":{"content":"READY"},"finish_reason":"stop"}]}'

    class Opener:
        def open(self, req, timeout):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data)
            captured["timeout"] = timeout
            return Response()

    client.opener = Opener()
    response = client.chat.completions.create(
        model="gemma4-e2b",
        messages=[{"role": "user", "content": "Reply exactly READY."}],
        max_completion_tokens=32,
    )

    assert captured["url"] == "http://127.0.0.1:9379/v1/chat/completions"
    assert captured["payload"]["model"] == "gemma4-e2b"
    assert captured["payload"]["max_tokens"] == 32
    assert captured["timeout"] == 60.0
    assert response.choices[0].message.content == "READY"
    assert response.choices[0].finish_reason == "stop"
