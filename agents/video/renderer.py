"""Local FFmpeg renderer for safe, deterministic video trimming and subtitles."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class RenderError(RuntimeError):
    """Raised when a video cannot be rendered."""


def _filter_path(path: Path) -> str:
    """Escape a path for FFmpeg's subtitles filter (not a shell)."""
    value = str(path.resolve())
    for char in ("\\", ":", "'", ",", "[", "]"):
        value = value.replace(char, "\\" + char)
    return f"'{value}'"


def render_video(
    input_path: str | Path,
    output_path: str | Path,
    *,
    start: float = 0,
    end: float | None = None,
    subtitles_path: str | Path | None = None,
    ffmpeg_bin: str | None = None,
    timeout: float = 120.0,
) -> Path:
    """Trim one input video and optionally burn an SRT subtitle file into an MP4.

    This function never invokes a shell. It does not upload, publish, or delete
    source media. Existing output files are never overwritten.
    """
    source = Path(input_path).expanduser()
    output = Path(output_path).expanduser()
    subtitles = Path(subtitles_path).expanduser() if subtitles_path else None

    if not source.is_file():
        raise RenderError(f"Input video not found: {source}")
    if source.resolve() == output.resolve():
        raise RenderError("Output path must differ from the input video")
    if output.exists():
        raise RenderError(f"Output file already exists: {output}")
    if output.suffix.lower() != ".mp4":
        raise RenderError("Output file must use the .mp4 extension")
    if timeout <= 0:
        raise RenderError("FFmpeg timeout must be greater than zero")
    if start < 0:
        raise RenderError("Start time must be zero or greater")
    if end is not None and end <= start:
        raise RenderError("End time must be greater than start time")
    if subtitles is not None and not subtitles.is_file():
        raise RenderError(f"Subtitle file not found: {subtitles}")

    executable = ffmpeg_bin or shutil.which("ffmpeg")
    if not executable:
        raise RenderError("FFmpeg is not installed or is not on PATH")

    output.parent.mkdir(parents=True, exist_ok=True)
    command = [executable, "-hide_banner", "-n"]
    if start:
        command.extend(["-ss", str(start)])
    command.extend(["-i", str(source)])
    if end is not None:
        command.extend(["-t", str(end - start)])
    if subtitles is not None:
        command.extend(["-vf", f"subtitles=filename={_filter_path(subtitles)}"])
    command.extend([
        "-map", "0:v:0",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(output),
    ])

    try:
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"FFmpeg render timed out after {timeout:g} seconds") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise RenderError(f"FFmpeg render failed: {detail[-1000:]}") from exc
    return output
