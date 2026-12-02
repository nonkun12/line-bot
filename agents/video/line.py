"""LINE video receive -> bounded FFmpeg render -> short-lived reply."""
from __future__ import annotations
import os
import subprocess
import tempfile
import threading
from pathlib import Path

MAX_INPUT_BYTES = 20 * 1024 * 1024

def register_video_handler(handler, configuration, public_base_url: str) -> None:
    from linebot.v3.webhooks import MessageEvent, VideoMessageContent
    from linebot.v3.messaging import (
        ApiClient, MessagingApi, MessagingApiBlob, ReplyMessageRequest,
        PushMessageRequest, VideoMessage, TextMessage,
    )

    @handler.add(MessageEvent, message=VideoMessageContent)
    def handle_video_message(event):
        user_id = getattr(event.source, "user_id", None)
        message_id = getattr(event.message, "id", None)
        if not user_id or not message_id:
            return
        from app import _processed_lock, _processed_message_ids, _MAX_TRACKED_IDS, _line_push
        from db import is_processed_event, create_processed_event
        from e2e_status import record_step
        with _processed_lock:
            if message_id in _processed_message_ids or is_processed_event(message_id):
                return
            if not create_processed_event(message_id, user_id=user_id, source="line_video"):
                return
            record_step("line_in", True)
            _processed_message_ids[message_id] = True
            if len(_processed_message_ids) > _MAX_TRACKED_IDS:
                _processed_message_ids.popitem(last=False)
        threading.Thread(
            target=_process_video, args=(event, str(user_id), str(message_id)),
            daemon=True, name="line-video-render",
        ).start()

    def _process_video(event, user_id: str, message_id: str):
        from app import app, _line_push
        from agents.video.renderer import render_video
        from core.line_video import store_video
        from e2e_status import record_step
        try:
            with ApiClient(configuration) as client:
                blob = MessagingApiBlob(client).get_message_content(message_id=message_id)
            if not isinstance(blob, (bytes, bytearray)) or not blob:
                raise ValueError("LINE video content is empty or unsupported")
            if len(blob) > MAX_INPUT_BYTES:
                raise ValueError("video exceeds 20 MiB limit")
            with tempfile.TemporaryDirectory(prefix="line-video-") as directory:
                root = Path(directory)
                source, output, poster = root / "source.bin", root / "render.mp4", root / "preview.jpg"
                source.write_bytes(blob)
                render_video(source, output)
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(output),
                     "-frames:v", "1", "-q:v", "4", str(poster)],
                    check=True, capture_output=True, timeout=30,
                )
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", str(output)],
                    check=True, capture_output=True, text=True, timeout=15,
                )
                duration = max(1000, min(int(float(probe.stdout.strip()) * 1000), 600000))
                video_token = store_video(output.read_bytes(), "video/mp4")
                poster_token = store_video(poster.read_bytes(), "image/jpeg")
            video_url = f"{public_base_url}/api/video/media/{video_token}"
            preview_url = f"{public_base_url}/api/video/media/{poster_token}"
            with ApiClient(configuration) as client:
                api = MessagingApi(client)
                message = VideoMessage(original_content_url=video_url,
                                        preview_image_url=preview_url, duration=duration)
                try:
                    api.reply_message(ReplyMessageRequest(reply_token=event.reply_token, messages=[message]))
                except Exception:
                    api.push_message(PushMessageRequest(to=user_id, messages=[message]))
            record_step("line_out", True)
        except Exception as exc:
            app.logger.exception("LINE VIDEO PIPELINE ERROR")
            try:
                _line_push(user_id, "動画処理に失敗しました。20 MiB以下の動画を再送してください。")
            except Exception:
                app.logger.exception("LINE VIDEO FALLBACK PUSH ERROR")
            record_step("line_out", False, error=type(exc).__name__,
                        error_location="agents.video.line._process_video")
