"""Deterministic short-video scripts sourced from the reviewed English lexicon.

This module creates a storyboard only. It does not claim to render or export video.
"""
from __future__ import annotations

import re
from typing import Any

from agents.english.core_image import get_core_image_quiz_entries


def build_english_short_video_plan(word: str) -> dict[str, Any] | None:
    """Build a fixed 25-second, five-scene plan for a reviewed dictionary word."""
    normalized = str(word or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z'-]{0,63}", normalized):
        return None

    entry = next(
        (item for item in get_core_image_quiz_entries() if item.word == normalized),
        None,
    )
    if entry is None:
        return None

    scenes = [
        {"seconds": 4, "heading": entry.word, "narration": f"{entry.word}（{entry.pronunciation}）"},
        {"seconds": 5, "heading": "コアイメージ", "narration": entry.core_image},
        {"seconds": 5, "heading": "語のパーツ", "narration": entry.parts},
        {"seconds": 6, "heading": "例文", "narration": entry.example},
        {
            "seconds": 5,
            "heading": "関連語",
            "narration": " / ".join(entry.related),
        },
    ]
    return {
        "word": entry.word,
        "duration_seconds": sum(scene["seconds"] for scene in scenes),
        "aspect_ratio": "9:16",
        "source": "reviewed_local_dictionary",
        "scenes": scenes,
        "note": entry.note,
    }


def format_english_short_video_plan(plan: dict[str, Any]) -> str:
    """Render a compact human-readable storyboard without adding new facts."""
    lines = [
        f"🎬 英単語ショート動画：{plan['word']}",
        f"想定尺：{plan['duration_seconds']}秒 / 縦型 {plan['aspect_ratio']}",
        "台本・絵コンテ（辞書の確認済み情報のみ）",
    ]
    elapsed = 0
    for index, scene in enumerate(plan["scenes"], start=1):
        start = elapsed
        elapsed += scene["seconds"]
        lines.append(
            f"{index}. {start:02d}-{elapsed:02d}秒｜{scene['heading']}：{scene['narration']}"
        )
    if plan.get("note"):
        lines.append(f"補足：{plan['note']}")
    lines.append("※これは台本・絵コンテです。MP4の生成・書き出しは未接続です。")
    return "\n".join(lines)
