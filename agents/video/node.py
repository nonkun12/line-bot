"""Video specialist agent foundation."""
from __future__ import annotations

import re

from core.agents import AgentRequest, AgentResponse
from agents.video.intents import is_video_intent
from agents.video.english_short import (
    build_english_short_video_plan,
    format_english_short_video_plan,
)


_ENGLISH_VIDEO_COMMAND = re.compile(
    r"(?:英単語動画|英単語の動画|english\s+word\s+video)\s+([a-z][a-z'-]{0,63})",
    re.IGNORECASE,
)


class VideoAgent:
    name = "video"
    description = "Video planning, scripting, storyboarding, shot design, and editing plans."
    priority = 84
    enabled = True

    def can_handle(self, request: AgentRequest) -> bool:
        return is_video_intent(request.message)

    def handle(self, request: AgentRequest) -> AgentResponse:
        text = request.message.casefold()
        word_match = _ENGLISH_VIDEO_COMMAND.search(request.message)
        if word_match:
            word = word_match.group(1)
            plan = build_english_short_video_plan(word)
            if plan is None:
                reply = (
                    f"「{word}」は確認済みローカル辞書にありません。"
                    "語源や意味を推測せず、動画台本の生成を保留しました。"
                )
                return AgentResponse(
                    text=reply,
                    metadata={"feature": self.name, "status": "needs_review", "mode": "english_word_short"},
                )
            return AgentResponse(
                text=format_english_short_video_plan(plan),
                metadata={
                    "feature": self.name,
                    "status": "script_ready",
                    "mode": "english_word_short",
                    "video_plan": plan,
                    "rendered": False,
                },
            )

        if any(k in text for k in ("台本", "script", "脚本")):
            mode = "script"
            reply = (
                "🎬 映像AIを起動しました。\n\n"
                "動画台本を、目的・尺・視聴者・構成に合わせて設計します。"
            )
        elif any(k in text for k in ("絵コンテ", "storyboard", "ショット")):
            mode = "storyboard"
            reply = (
                "🎬 映像AIを起動しました。\n\n"
                "絵コンテ、ショットリスト、カット構成を設計します。"
            )
        elif any(k in text for k in ("編集", "カット", "字幕")):
            mode = "editing"
            reply = (
                "🎬 映像AIを起動しました。\n\n"
                "カット、字幕、BGM、トランジションなどの編集設計を支援します。\n"
                "動画ファイルの実編集・書き出し・配信連携はまだ接続していません。"
            )
        else:
            mode = "video_planning"
            reply = (
                "🎬 映像AIを起動しました。\n\n"
                "動画企画、構成、台本、絵コンテ、編集方針を支援します。\n"
                "英単語の台本は「英単語動画 inspect」の形式で作成できます。\n"
                "動画の実生成・書き出し連携は後段で接続します。"
            )

        return AgentResponse(
            text=reply,
            metadata={"feature": self.name, "status": "online", "mode": mode},
        )


agent = VideoAgent()
