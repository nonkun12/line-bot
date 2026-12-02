"""Bounded, short-lived file store for LINE video replies."""
from __future__ import annotations

import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(tempfile.gettempdir()) / "line-video-replies"
_LOCK = threading.Lock()
_MAX_ITEMS = 2
_MAX_TOTAL_BYTES = 48 * 1024 * 1024
_TTL = 300
_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

@dataclass(frozen=True)
class StoredVideo:
    path: Path
    mime_type: str
    expires_at: float

def _ensure_root() -> None:
    _ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        _ROOT.chmod(0o700)
    except OSError:
        pass

def _purge(now: float) -> list[Path]:
    removed = []
    if not _ROOT.exists():
        return removed
    for meta in _ROOT.glob("*.meta"):
        try:
            fields = meta.read_text(encoding="ascii").split("\\n")
            expires = float(fields[0])
            data_name = fields[1]
            data_path = _ROOT / data_name
            if expires <= now:
                data_path.unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
                removed.append(data_path)
        except (OSError, ValueError, IndexError):
            meta.unlink(missing_ok=True)
    return removed

def _entries():
    result = []
    if not _ROOT.exists():
        return result
    for meta in _ROOT.glob("*.meta"):
        try:
            fields = meta.read_text(encoding="ascii").split("\\n")
            path = _ROOT / fields[1]
            if path.is_file():
                result.append((float(fields[0]), meta, path, fields[2]))
        except (OSError, ValueError, IndexError):
            continue
    return result

def store_video(data: bytes, mime_type: str = "video/mp4", ttl: int = _TTL) -> str:
    payload = bytes(data)
    if not payload:
        raise ValueError("video data is empty")
    if len(payload) > _MAX_TOTAL_BYTES:
        raise ValueError("video exceeds storage limit")
    suffix = ".mp4" if mime_type == "video/mp4" else ".jpg" if mime_type == "image/jpeg" else None
    if suffix is None:
        raise ValueError("unsupported media type")
    token = secrets.token_urlsafe(32)
    now = time.time()
    _ensure_root()
    with _LOCK:
        _purge(now)
        entries = _entries()
        total = sum(item[2].stat().st_size for item in entries)
        while len(entries) >= _MAX_ITEMS or total + len(payload) > _MAX_TOTAL_BYTES:
            if not entries:
                raise ValueError("video storage capacity exceeded")
            oldest = min(entries, key=lambda item: item[0])
            size = oldest[2].stat().st_size
            oldest[2].unlink(missing_ok=True)
            oldest[1].unlink(missing_ok=True)
            total -= size
            entries.remove(oldest)
        data_path = _ROOT / f"{token}{suffix}"
        meta_path = _ROOT / f"{token}.meta"
        fd = os.open(data_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        expires = now + max(30, min(int(ttl), 600))
        meta_path.write_text(f"{expires}\\n{data_path.name}\\n{mime_type}", encoding="ascii")
        meta_path.chmod(0o600)
    return token

def get_video(token: str) -> StoredVideo | None:
    if not token or len(token) > 128 or any(ch not in _TOKEN_CHARS for ch in token):
        return None
    with _LOCK:
        _purge(time.time())
        for expires, _meta, path, mime_type in _entries():
            if path.name.startswith(token + "."):
                return StoredVideo(path=path, mime_type=mime_type, expires_at=expires)
    return None
