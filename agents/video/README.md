# Video AI: local rendering

The video specialist can now render a local MP4 using FFmpeg. The first safe
slice supports trimming one source video and optionally burning an SRT subtitle
file into the result. It does not upload, publish, or modify the source file.

## Install

Install FFmpeg with Homebrew on macOS:

```bash
brew install ffmpeg
```

FFmpeg must be available on `PATH`. Python dependencies are not required for
the renderer.

## Render

From the repository root:

```bash
python -m agents.video.cli \
  --input ./input.mov \
  --output ./output/final.mp4 \
  --start 3.0 \
  --end 42.0 \
  --subtitles ./captions.srt
```

Omit `--subtitles` to render without captions. Omit `--start` and `--end`
to keep the full clip. Times are seconds. The output path must end in `.mp4`.

## Current boundary

- Implemented: local FFmpeg trim, optional SRT burn-in, MP4/H.264/AAC output.
- Not yet connected: LINE video upload/download, BGM mixing, transitions,
  remote rendering, and automatic distribution.
- No external API or paid service is used.
