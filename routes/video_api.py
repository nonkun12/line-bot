"""Short-lived, token-protected media endpoints used by LINE VideoMessage."""
from __future__ import annotations

from flask import Blueprint, jsonify, send_file

from core.line_video import get_video

video_api_bp = Blueprint("video_api", __name__)

@video_api_bp.route("/api/video/media/<token>", methods=["GET"])
def video_media(token: str):
    item = get_video(token)
    if item is None or not item.path.is_file():
        return jsonify({"ok": False, "error": "video not found"}), 404
    response = send_file(
        item.path,
        mimetype=item.mime_type,
        as_attachment=False,
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
