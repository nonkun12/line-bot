from agents.video.english_short import (
    build_english_short_video_plan,
    format_english_short_video_plan,
)
from agents.video.node import VideoAgent
from core.agents import AgentRequest


def test_builds_fixed_length_plan_from_reviewed_dictionary_entry():
    plan = build_english_short_video_plan("inspect")

    assert plan is not None
    assert plan["word"] == "inspect"
    assert plan["duration_seconds"] == 25
    assert plan["aspect_ratio"] == "9:16"
    assert plan["source"] == "reviewed_local_dictionary"
    assert [scene["seconds"] for scene in plan["scenes"]] == [4, 5, 5, 6, 5]
    assert "中をよく見る" in plan["scenes"][1]["narration"]


def test_unknown_word_does_not_generate_unverified_video_content():
    assert build_english_short_video_plan("not-in-dictionary") is None
    assert build_english_short_video_plan("../secret") is None


def test_video_agent_returns_word_script_and_marks_not_rendered():
    response = VideoAgent().handle(
        AgentRequest(user_id="U1", message="英単語動画 inspect")
    )

    assert response.metadata["mode"] == "english_word_short"
    assert response.metadata["status"] == "script_ready"
    assert response.metadata["rendered"] is False
    assert "MP4" in response.text


def test_video_agent_fails_closed_for_unknown_word():
    response = VideoAgent().handle(
        AgentRequest(user_id="U1", message="英単語動画 unknownword")
    )

    assert response.metadata["status"] == "needs_review"
    assert "推測せず" in response.text


def test_storyboard_format_has_contiguous_timestamps():
    plan = build_english_short_video_plan("respect")
    assert plan is not None

    rendered = format_english_short_video_plan(plan)
    assert "00-04秒" in rendered
    assert "04-09秒" in rendered
    assert "20-25秒" in rendered
    assert "MP4の生成・書き出しは未接続" in rendered
