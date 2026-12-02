from core.line_video import get_video, store_video

def test_video_store_round_trip_and_missing_token():
    token = store_video(b"mp4-bytes")
    item = get_video(token)
    assert item is not None
    assert item.path.read_bytes() == b"mp4-bytes"
    assert item.mime_type == "video/mp4"
    assert get_video("not-a-real-token") is None

def test_video_store_rejects_empty_payload():
    import pytest
    with pytest.raises(ValueError):
        store_video(b"")
