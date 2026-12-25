from __future__ import annotations

import json
import socket
import stat
import threading
from pathlib import Path

import pytest

from scripts import gemma_model_broker as broker_module
from scripts.gemma_model_broker import GemmaModelBroker, _validate_payload


def _payload(**overrides):
    value = {
        "model": "gemma4-e2b",
        "messages": [
            {"role": "system", "content": "Return JSON."},
            {"role": "user", "content": "Return {\"ok\": true}."},
        ],
        "temperature": 0,
        "max_tokens": 128,
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    value.update(overrides)
    return json.dumps(value).encode()


def test_broker_accepts_only_bounded_gemma_chat_contract():
    normalized = json.loads(_validate_payload(_payload()))
    assert normalized["model"] == "gemma4-e2b"
    assert normalized["stream"] is False


@pytest.mark.parametrize("overrides", [
    {"model": "other-model"},
    {"stream": True},
    {"temperature": 0.1},
    {"temperature": False},
    {"max_tokens": 8193},
    {"tools": [{"type": "function"}]},
    {"response_format": {"type": "json_schema", "json_schema": {}}},
    {"messages": [{"role": "assistant", "content": "not allowed"}]},
])
def test_broker_rejects_unapproved_request_shapes(overrides):
    with pytest.raises(ValueError):
        _validate_payload(_payload(**overrides))


def test_broker_unix_socket_round_trip_uses_fixed_proxy_and_private_permissions(tmp_path, monkeypatch):
    response = {
        "choices": [{"message": {"content": "{\"ok\": true}"}, "finish_reason": "stop"}]
    }
    seen = []

    def fake_proxy(raw):
        seen.append(json.loads(raw))
        return 200, json.dumps(response).encode()

    monkeypatch.setattr(broker_module, "_proxy", fake_proxy)
    socket_path = tmp_path / "broker.sock"
    broker = GemmaModelBroker(socket_path).start()
    try:
        assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(3)
        client.connect(str(socket_path))
        body = _payload()
        request = (
            b"POST /v1/chat/completions HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        client.sendall(request)
        chunks = []
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
        client.close()
        raw = b"".join(chunks)
        assert raw.startswith(b"HTTP/1.1 200 OK")
        response_body = raw.split(b"\r\n\r\n", 1)[1]
        parsed = json.loads(response_body)
        assert json.loads(parsed["choices"][0]["message"]["content"]) == {"ok": True}
        assert len(seen) == 1 and seen[0]["model"] == "gemma4-e2b"
    finally:
        broker.close()
    assert not socket_path.exists()


def test_broker_rejects_wrong_route_without_calling_upstream(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(broker_module, "_proxy", lambda raw: called.append(raw) or (200, b"{}"))
    socket_path = tmp_path / "broker.sock"
    broker = GemmaModelBroker(socket_path).start()
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(3)
        client.connect(str(socket_path))
        client.sendall(b"GET /v1/models HTTP/1.1\r\nHost: local\r\n\r\n")
        response = client.recv(4096)
        client.close()
        assert response.startswith(b"HTTP/1.1 404")
        assert called == []
    finally:
        broker.close()
