"""Video analysis: ffprobe metadata inspection and Gemini reference reel deconstruction."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tools.video_engine import REPO_ROOT, load_env


def probe_video(video_path: str | Path) -> dict[str, Any]:
    """Return video duration, dimensions, fps, and audio presence via ffprobe."""
    p = Path(video_path)
    if not p.is_file():
        raise FileNotFoundError(f"Video file not found: {p}")
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(p),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    fps_raw = str(v_stream.get("r_frame_rate") or "0/1")
    num, _, den = fps_raw.partition("/")
    fps = round(float(num) / float(den), 3) if den and float(den) else 0.0
    return {
        "path": str(p),
        "duration": float(data.get("format", {}).get("duration", 0.0)),
        "width": int(v_stream.get("width", 0)),
        "height": int(v_stream.get("height", 0)),
        "fps": fps,
        "has_audio": has_audio,
    }


def analyze_reference_reel(
    url_or_path: str,
    *,
    gcp_project: str | None = None,
    gcp_location: str = "global",
    analysis_model: str = "gemini-3.5-flash-lite",
) -> str:
    """Download (if URL) and analyze a reference reel with Gemini."""
    from google import genai
    from google.genai import types

    load_env()
    project = gcp_project or os.environ.get("GOOGLE_CLOUD_PROJECT")
    local_dir = REPO_ROOT / "local" / "analyze"
    local_dir.mkdir(parents=True, exist_ok=True)

    p = Path(url_or_path)
    if p.exists():
        video_path = p
    else:
        reel_id = re.sub(r"[^a-zA-Z0-9_-]", "", url_or_path.rstrip("/").split("/")[-1]) or "sample"
        video_path = local_dir / f"ref_reel_{reel_id}.mp4"
        if not video_path.exists():
            subprocess.run(
                ["uv", "run", "yt-dlp", "-o", str(video_path), "--merge-output-format", "mp4", url_or_path],
                cwd=str(REPO_ROOT),
                check=True,
            )

    audio_mp3 = local_dir / f"{video_path.stem}_16k.mp3"
    if not audio_mp3.exists():
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(video_path),
                "-vn", "-ar", "16000", "-ac", "1", "-b:a", "64k",
                str(audio_mp3), "-loglevel", "error",
            ],
            check=True,
        )

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if api_key:
        client = genai.Client(api_key=api_key, vertexai=False, enterprise=False)
    else:
        client = genai.Client(enterprise=True, project=project, location=gcp_location)
    part = types.Part.from_bytes(data=audio_mp3.read_bytes(), mime_type="audio/mp3")
    prompt = (
        "Phân tích video/audio này để clone sang kịch bản UGC ngắn:\n"
        "1. Chép lại transcript chính xác.\n"
        "2. Trả lời 4 câu hỏi cốt lõi của câu chuyện:\n"
        "   - Nhân vật muốn gì?\n"
        "   - Vì sao phải làm điều đó ngay bây giờ?\n"
        "   - Điều gì cản đường họ?\n"
        "   - Cái kết có trả lời được câu 'để làm gì?' không?\n"
        "3. Tóm tắt chủ đề, nỗi đau (pain point), cấu trúc Hook - Body - Kết.\n"
        "4. Đề xuất các phân cảnh 10s (mỗi cảnh tổng 18-24 chữ tiếng Việt để tốc độ đọc 1.0x-1.15x)."
    )
    res = client.models.generate_content(model=analysis_model, contents=[part, prompt])
    print(res.text)
    return res.text


__all__ = ["analyze_reference_reel", "probe_video"]
