"""Command-line entry point for the local Video AI renderer."""
from __future__ import annotations

import argparse
import sys

from agents.video.renderer import RenderError, render_video


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Trim a video and optionally burn SRT subtitles into an MP4."
    )
    parser.add_argument("--input", required=True, help="Source video path")
    parser.add_argument("--output", required=True, help="Output .mp4 path")
    parser.add_argument("--start", type=float, default=0, help="Trim start in seconds")
    parser.add_argument("--end", type=float, help="Trim end in seconds")
    parser.add_argument("--subtitles", help="Optional .srt subtitle file")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output = render_video(
            args.input,
            args.output,
            start=args.start,
            end=args.end,
            subtitles_path=args.subtitles,
        )
    except RenderError as exc:
        print(f"Video render error: {exc}", file=sys.stderr)
        return 2
    print(f"Rendered MP4: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
