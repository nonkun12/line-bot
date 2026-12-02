from pathlib import Path
import subprocess

import pytest

from agents.video.renderer import RenderError, render_video


def test_render_builds_safe_ffmpeg_command_with_trim_and_subtitles(tmp_path, monkeypatch):
    source = tmp_path / "source.mov"
    source.write_bytes(b"video")
    subtitles = tmp_path / "captions.srt"
    subtitles.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    output = tmp_path / "out" / "final.mp4"
    calls = []

    monkeypatch.setattr("agents.video.renderer.shutil.which", lambda _: "/usr/bin/ffmpeg")
    monkeypatch.setattr(
        "agents.video.renderer.subprocess.run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )

    result = render_video(
        source, output, start=2.5, end=8.0, subtitles_path=subtitles
    )

    assert result == output
    command, kwargs = calls[0]
    assert command[:5] == ["/usr/bin/ffmpeg", "-hide_banner", "-n", "-ss", "2.5"]
    assert "-y" not in command
    assert command[command.index("-t") + 1] == "5.5"
    assert any(arg.startswith("subtitles=filename=") for arg in command)
    assert "-map" in command and "0:a?" in command
    assert kwargs == {"check": True, "capture_output": True, "text": True}


def test_render_rejects_missing_input(tmp_path):
    with pytest.raises(RenderError, match="Input video not found"):
        render_video(tmp_path / "missing.mov", tmp_path / "out.mp4", ffmpeg_bin="ffmpeg")


def test_render_rejects_invalid_trim_and_same_output(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    with pytest.raises(RenderError, match="greater than start"):
        render_video(source, tmp_path / "out.mp4", start=4, end=4, ffmpeg_bin="ffmpeg")
    with pytest.raises(RenderError, match="differ from"):
        render_video(source, source, ffmpeg_bin="ffmpeg")


def test_render_rejects_missing_subtitles_and_non_mp4_output(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    with pytest.raises(RenderError, match="Subtitle file not found"):
        render_video(
            source, tmp_path / "out.mp4",
            subtitles_path=tmp_path / "missing.srt", ffmpeg_bin="ffmpeg"
        )
    with pytest.raises(RenderError, match=".mp4"):
        render_video(source, tmp_path / "out.mov", ffmpeg_bin="ffmpeg")


def test_render_reports_ffmpeg_failure(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    monkeypatch.setattr(
        "agents.video.renderer.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, args[0], stderr="codec unavailable")
        ),
    )
    with pytest.raises(RenderError, match="codec unavailable"):
        render_video(source, tmp_path / "out.mp4", ffmpeg_bin="ffmpeg")


def test_render_refuses_to_overwrite_existing_output(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    output = tmp_path / "existing.mp4"
    output.write_bytes(b"keep-me")
    called = []
    monkeypatch.setattr("agents.video.renderer.subprocess.run", lambda *a, **k: called.append(a))

    with pytest.raises(RenderError, match="already exists"):
        render_video(source, output, ffmpeg_bin="ffmpeg")

    assert output.read_bytes() == b"keep-me"
    assert called == []
