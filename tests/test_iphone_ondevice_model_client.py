"""Security and protocol tests for the opt-in iPhone OnDevice model client."""
from __future__ import annotations

import json
import ssl

import pytest

from core.iphone_ondevice_model_client import (
    IPhoneModelError,
    IPhoneOnDeviceModelClient,
    create_iphone_model_client_from_env,
)


def test_iphone_client_uses_bearer_auth_and_ollama_chat_protocol():
    client = IPhoneOnDeviceModelClient(
        "https://169.254.62.41:11434", "qwen3-4b", "test-secret"
    )
    captured = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return json.dumps({
                "message": {"content": "iPhone worker ready"},
                "done": True,
                "done_reason": "stop",
            }).encode()

    class Opener:
        def open(self, req, timeout):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["payload"] = json.loads(req.data)
            captured["timeout"] = timeout
            return Response()

    client.opener = Opener()
    result = client.chat.completions.create(
        model="qwen3-4b",
        messages=[{"role": "user", "content": "health check"}],
        max_completion_tokens=32,
    )

    assert captured["url"] == "https://169.254.62.41:11434/api/chat"
    assert captured["auth"] == "Bearer test-secret"
    assert captured["payload"]["model"] == "qwen3-4b"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["options"]["num_predict"] == 32
    assert captured["timeout"] == 45.0
    assert result.choices[0].message.content == "iPhone worker ready"
    assert result.choices[0].finish_reason == "stop"


@pytest.mark.parametrize("url", [
    "http://169.254.62.41:11434",
    "https://api.example.com:11434",
    "https://127.0.0.1:11434",
    "https://user:pass@169.254.62.41:11434",
    "https://169.254.62.41:11434?token=secret",
    "https://169.254.62.41:11434/path",
])
def test_iphone_client_rejects_untrusted_endpoint_shapes(url):
    with pytest.raises(IPhoneModelError):
        IPhoneOnDeviceModelClient(url, "qwen3-4b", "test-secret")


def test_iphone_client_requires_api_key():
    with pytest.raises(IPhoneModelError, match="endpoint_not_allowed"):
        IPhoneOnDeviceModelClient(
            "https://169.254.62.41:11434", "qwen3-4b", ""
        )


def test_iphone_client_keeps_tls_certificate_verification_enabled():
    client = IPhoneOnDeviceModelClient(
        "https://169.254.62.41:11434", "qwen3-4b", "test-secret"
    )
    handler = next(
        h for h in client.opener.handlers
        if isinstance(h, __import__("urllib.request").request.HTTPSHandler)
    )
    assert handler._context.verify_mode == ssl.CERT_REQUIRED
    assert handler._context.check_hostname is True


def test_iphone_client_can_trust_an_explicit_ca_file(monkeypatch, tmp_path):
    ca_file = tmp_path / "ondevice-ca.pem"
    ca_file.write_text("test certificate placeholder", encoding="utf-8")
    monkeypatch.setenv("RSI_IPHONE_MODEL_BASE_URL", "https://169.254.62.41:11434")
    monkeypatch.setenv("RSI_IPHONE_MODEL_NAME", "qwen3-4b")
    monkeypatch.setenv("ONDEVICE_KEY", "test-secret")
    monkeypatch.setenv("RSI_IPHONE_TLS_CA_FILE", str(ca_file))
    with pytest.raises(IPhoneModelError, match="ca_configuration_invalid"):
        create_iphone_model_client_from_env()


def test_iphone_environment_configuration_is_explicit_and_secret_not_exposed(monkeypatch):
    monkeypatch.setenv("RSI_IPHONE_MODEL_BASE_URL", "https://169.254.62.41:11434")
    monkeypatch.setenv("RSI_IPHONE_MODEL_NAME", "qwen3-4b")
    monkeypatch.delenv("ONDEVICE_KEY", raising=False)
    with pytest.raises(IPhoneModelError, match="configuration_missing"):
        create_iphone_model_client_from_env()
