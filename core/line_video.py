"""Bounded, short-lived in-memory store for LINE video replies."""
from __future__ import annotations
import secrets
import threading
import time
from dataclasses import dataclass

@dataclass(frozen=True)
class StoredVideo:
    data: bytes
    mime_type: str
    expires_at: float

_LOCK = threading.Lock()
_STORE: dict[str, StoredVideo] = {}
_MAX_ITEMS = 2
_MAX_TOTAL_BYTES = 48 * 1024 * 1024
_TTL = 300

def _purge(now: float) -> None:
    for token in [key for key, item in _STORE.items() if item.expires_at <= now]:
        _STORE.pop(token, None)

def _total_bytes() -> int:
    return sum(len(item.data) for item in _STORE.values())

def store_video(data: bytes, mime_type: str = "video/mp4", ttl: int = _TTL) -> str:
    payload = bytes(data)
    if not payload:
        raise ValueError("video data is empty")
    if len(payload) > _MAX_TOTAL_BYTES:
        raise ValueError("video exceeds storage limit")
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _LOCK:
        _purge(now)
        while len(_STORE) >= _MAX_ITEMS or _total_bytes() + len(payload) > _MAX_TOTAL_BYTES:
            if not _STORE:
                raise ValueError("video storage capacity exceeded")
            oldest = min(_STORE, key=lambda key: _STORE[key].expires_at)
            _STORE.pop(oldest, None)
        _STORE[token] = StoredVideo(payload, mime_type, now + max(30, min(int(ttl), 600)))
    return token

def get_video(token: str) -> StoredVideo | None:
    if not token:
        return None
    with _LOCK:
        _purge(time.time())
        return _STORE.get(token)
