import pytest

from core import line_video
from core.line_video import get_video, store_video


def test_video_store_round_trip_and_missing_token():
    token = store_video(b"mp4-bytes")
    item = get_video(token)
    assert item is not None
    assert item.path.read_bytes() == b"mp4-bytes"
    assert item.mime_type == "video/mp4"
    assert get_video("not-a-real-token") is None


def test_video_store_rejects_empty_payload():
    with pytest.raises(ValueError, match="empty"):
        store_video(b"")


def test_video_store_rejects_unsupported_mime_type():
    with pytest.raises(ValueError, match="unsupported media type"):
        store_video(b"data", "application/octet-stream")


def test_video_store_expires_and_removes_metadata(monkeypatch):
    token = store_video(b"mp4-bytes", ttl=30)
    item = get_video(token)
    assert item is not None
    metadata = item.path.with_suffix(".meta")
    assert metadata.exists()

    monkeypatch.setattr(line_video.time, "time", lambda: item.expires_at + 1)
    assert get_video(token) is None
    assert not item.path.exists()
    assert not metadata.exists()


def test_video_store_rejects_invalid_token_characters():
    assert get_video("../outside") is None
