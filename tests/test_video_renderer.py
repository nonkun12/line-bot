from pathlib import Path
import json
import shutil
import subprocess

import pytest

from agents.video.renderer import RenderError, render_video


def test_render_builds_safe_ffmpeg_command_with_trim_and_subtitles(tmp_path, monkeypatch):
    source = tmp_path / "source.mov"
    source.write_bytes(b"video")
    subtitles = tmp_path / "captions.srt"
    subtitles.write_text("1\\n00:00:00,000 --> 00:00:01,000\\nHello\\n", encoding="utf-8")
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
    assert kwargs == {"check": True, "capture_output": True, "text": True, "timeout": 120.0}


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



def test_render_enforces_timeout_and_reports_timeout(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    output = tmp_path / "out.mp4"
    seen = {}

    def timeout_run(command, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr("agents.video.renderer.subprocess.run", timeout_run)

    with pytest.raises(RenderError, match="timed out after 120 seconds"):
        render_video(source, output, ffmpeg_bin="ffmpeg")

    assert seen["timeout"] == 120.0


def test_render_rejects_nonpositive_timeout(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    with pytest.raises(RenderError, match="timeout must be greater than zero"):
        render_video(source, tmp_path / "out.mp4", ffmpeg_bin="ffmpeg", timeout=0)


def test_render_creates_playable_mp4_with_trimmed_video_audio_and_subtitles(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg and ffprobe are required for the media integration test")

    source = tmp_path / "fixture.mp4"
    subtitles = tmp_path / "captions.srt"
    output = tmp_path / "rendered.mp4"
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100",
            "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(source),
        ],
        check=True, capture_output=True, text=True,
    )
    subtitles.write_text(
        "1\\n00:00:00,200 --> 00:00:01,400\\nE2E TEST\\n",
        encoding="utf-8",
    )

    render_video(source, output, start=0.2, end=1.7, subtitles_path=subtitles)

    assert output.is_file() and output.stat().st_size > 0
    probe = subprocess.run(
        [
            ffprobe, "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name", "-of", "json",
            str(output),
        ],
        check=True, capture_output=True, text=True,
    )
    media = json.loads(probe.stdout)
    assert 1.3 <= float(media["format"]["duration"]) <= 1.7
    streams = {(item["codec_type"], item["codec_name"]) for item in media["streams"]}
    assert ("video", "h264") in streams
    assert ("audio", "aac") in streams
