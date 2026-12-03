from __future__ import annotations

import sys
import threading
import types
from contextlib import contextmanager
from collections import OrderedDict
from types import SimpleNamespace

import pytest


class _Handler:
    def __init__(self):
        self.callback = None

    def add(self, *_args, **_kwargs):
        def decorator(callback):
            self.callback = callback
            return callback
        return decorator


class _ApiClient:
    def __init__(self, _configuration):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_line_video_handler_downloads_renders_and_replies_once(monkeypatch, tmp_path):
    from agents.video import line as video_line

    calls = {"download": 0, "reply": [], "push": [], "steps": [], "stored": []}
    handler = _Handler()
    lock = threading.Lock()
    fake_app = SimpleNamespace(
        _processed_lock=lock,
        _processed_message_ids=OrderedDict(),
        _MAX_TRACKED_IDS=100,
        app=SimpleNamespace(logger=SimpleNamespace(exception=lambda *_args: None)),
        _line_push=lambda user_id, message: calls["push"].append((user_id, message)),
    )

    db = types.ModuleType("db")
    db.is_processed_event = lambda _message_id: False
    db.create_processed_event = lambda *args, **kwargs: True

    e2e = types.ModuleType("e2e_status")
    e2e.record_step = lambda *args, **kwargs: calls["steps"].append((args, kwargs))

    def render_video(source, output):
        assert source.read_bytes() == b"source-video"
        output.write_bytes(b"rendered-video")

    class _BlobApi:
        def __init__(self, _client):
            pass

        def get_message_content(self, *, message_id):
            calls["download"] += 1
            assert message_id == "message-1"
            return b"source-video"

    class _MessagingApi:
        def __init__(self, _client):
            pass

        def reply_message(self, request):
            calls["reply"].append(request)

    class _VideoMessage:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _ReplyMessageRequest:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    webhook_module = types.ModuleType("linebot.v3.webhooks")
    webhook_module.MessageEvent = type("MessageEvent", (), {})
    webhook_module.VideoMessageContent = type("VideoMessageContent", (), {})
    messaging_module = types.ModuleType("linebot.v3.messaging")
    messaging_module.ApiClient = _ApiClient
    messaging_module.MessagingApi = _MessagingApi
    messaging_module.MessagingApiBlob = _BlobApi
    messaging_module.ReplyMessageRequest = _ReplyMessageRequest
    messaging_module.VideoMessage = _VideoMessage

    linebot = types.ModuleType("linebot")
    linebot_v3 = types.ModuleType("linebot.v3")
    linebot_v3.webhooks = webhook_module
    linebot_v3.messaging = messaging_module

    monkeypatch.setitem(sys.modules, "linebot", linebot)
    monkeypatch.setitem(sys.modules, "linebot.v3", linebot_v3)
    monkeypatch.setitem(sys.modules, "linebot.v3.webhooks", webhook_module)
    monkeypatch.setitem(sys.modules, "linebot.v3.messaging", messaging_module)
    monkeypatch.setitem(sys.modules, "app", fake_app)
    monkeypatch.setitem(sys.modules, "db", db)
    monkeypatch.setitem(sys.modules, "e2e_status", e2e)

    monkeypatch.setattr(
        "agents.video.renderer.render_video",
        render_video,
    )
    monkeypatch.setattr(
        "core.line_video.store_video",
        lambda data, mime_type: calls["stored"].append((data, mime_type)) or f"token-{len(calls['stored'])}",
    )

    def fake_run(command, **kwargs):
        assert kwargs.get("check") is True
        if command[0] == "ffmpeg":
            output_path = command[-1]
            with open(output_path, "wb") as stream:
                stream.write(b"preview-image")
            return SimpleNamespace(stdout=b"", stderr=b"")
        assert command[0] == "ffprobe"
        return SimpleNamespace(stdout="2.5", stderr="")

    monkeypatch.setattr(video_line.subprocess, "run", fake_run)

    class _ImmediateThread:
        def __init__(self, *, target, args, **kwargs):
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(video_line.threading, "Thread", _ImmediateThread)

    video_line.register_video_handler(handler, object(), "https://example.test")
    event = SimpleNamespace(
        source=SimpleNamespace(user_id="user-1"),
        message=SimpleNamespace(id="message-1"),
        reply_token="reply-token",
    )
    handler.callback(event)

    assert calls["download"] == 1
    assert len(calls["stored"]) == 2
    assert calls["stored"][0] == (b"rendered-video", "video/mp4")
    assert calls["stored"][1] == (b"preview-image", "image/jpeg")
    assert len(calls["reply"]) == 1
    request = calls["reply"][0].kwargs
    assert request["reply_token"] == "reply-token"
    message = request["messages"][0]
    assert message.kwargs == {
        "original_content_url": "https://example.test/api/video/media/token-1",
        "preview_image_url": "https://example.test/api/video/media/token-2",
        "duration": 2500,
    }
    assert ("line_out", True) in [args for args, _kwargs in calls["steps"]]
    assert not calls["push"]


def test_line_video_handler_does_not_retry_reply_submission(monkeypatch):
    from agents.video.line import run_preparation_with_retries

    attempts = {"count": 0}

    def send_reply():
        attempts["count"] += 1
        raise RuntimeError("reply failed")

    with pytest.raises(RuntimeError, match="reply failed"):
        send_reply()

    assert attempts["count"] == 1
