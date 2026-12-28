"""Video specialist agent foundation."""
from __future__ import annotations

from core.agents import AgentRequest, AgentResponse
from agents.video.intents import is_video_intent


class VideoAgent:
    name = "video"
    description = "Video planning plus local FFmpeg trimming and subtitle rendering."
    priority = 84
    enabled = True

    def can_handle(self, request: AgentRequest) -> bool:
        return is_video_intent(request.message)

    def handle(self, request: AgentRequest) -> AgentResponse:
        text = request.message.casefold()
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
                "FFmpegによる動画のトリミング、SRT字幕の焼き込み、MP4書き出しに対応しました。"
                "ローカル実行は agents.video.cli を使用します。\n"
                "LINEからの動画ファイル受け渡し、BGM・トランジション、配信連携は未接続です。"
            )
        else:
            mode = "video_planning"
            reply = (
                "🎬 映像AIを起動しました。\n\n"
                "動画企画、構成、台本、絵コンテ、編集方針を支援します。\n"
                "ローカル動画のカット・SRT字幕・MP4書き出しはFFmpegで実行できます。"
            )

        return AgentResponse(
            text=reply,
            metadata={"feature": self.name, "status": "online", "mode": mode},
        )


agent = VideoAgent()
