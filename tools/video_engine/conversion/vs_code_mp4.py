"""Convert any video to VS Code webview/preview-compatible MP4 (H.264 Baseline + MP3)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


def build_ffmpeg_cmd(src: Path, dst: Path, crf: int = 21, audio_bitrate: str = "160k") -> list[str]:
    return [
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-c:v", "libx264", "-profile:v", "baseline", "-level:v", "4.0",
        "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", str(crf),
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "libmp3lame", "-b:a", audio_bitrate, "-ar", "44100",
        "-movflags", "+faststart", str(dst),
    ]


def convert_for_vscode(src: Path, dst: Path | None = None, crf: int = 21, audio_bitrate: str = "160k") -> Path:
    if not src.is_file():
        raise FileNotFoundError(src)
    out = dst or src.with_name(f"{src.stem}_vscode.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(build_ffmpeg_cmd(src, out, crf=crf, audio_bitrate=audio_bitrate), check=True)
    return out


def probe_streams(path: Path) -> list[dict]:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,profile,pix_fmt", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout).get("streams", [])


def _check() -> None:
    cmd = build_ffmpeg_cmd(Path("in.mp4"), Path("out.mp4"))
    assert "baseline" in cmd and "libmp3lame" in cmd and "+faststart" in cmd
    print("OK")


def main() -> int:
    ap = argparse.ArgumentParser(description="Convert video to VS Code-compatible MP4 (H.264 Baseline + MP3).")
    ap.add_argument("input", nargs="?", type=Path, help="Source video path")
    ap.add_argument("-o", "--output", type=Path, help="Output MP4 path (default: <input>_vscode.mp4)")
    ap.add_argument("--crf", type=int, default=21, help="libx264 CRF quality (default: 21)")
    ap.add_argument("--audio-bitrate", default="160k", help="MP3 bitrate (default: 160k)")
    ap.add_argument("--check", action="store_true", help="Run self-check and exit")
    args = ap.parse_args()
    if args.check:
        _check()
        return 0
    if not args.input:
        ap.error("input is required unless --check is passed")
    out = convert_for_vscode(args.input, args.output, crf=args.crf, audio_bitrate=args.audio_bitrate)
    print(f"Created {out} -> {probe_streams(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
