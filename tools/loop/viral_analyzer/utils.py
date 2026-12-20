"""Shared generic text/JSON/env helpers; media & URL helpers re-exported from collect/."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
import unicodedata

from loop.viral_analyzer.collect.urls import (
    SHORT_REDIRECT_MARKERS,
    is_short_redirect_url,
    resolve_short_url,
)
from loop.viral_analyzer.collect.video import (
    FFMPEG_BIN,
    download_video_stream,
    extract_audio_ffmpeg,
    extract_video_frames,
    ffmpeg_bin,
    video_duration_sec,
)


def strip_accents(text: str) -> str:
    """Convert Vietnamese/Unicode text to ASCII-folded text (preserving d/D for đ/Đ)."""
    replaced = (text or "").replace("đ", "d").replace("Đ", "D")
    return "".join(
        ch for ch in unicodedata.normalize("NFD", replaced)
        if unicodedata.category(ch) != "Mn"
    )


def slugify(text: str, default: str = "item") -> str:
    """Convert Unicode/Vietnamese text into a lowercase ASCII URL/filename slug."""
    ascii_text = strip_accents(text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-") or default


def extract_json_candidates(text: str) -> List[str]:
    """Extract candidate JSON substrings (raw, fenced code blocks, [...] and {...})."""
    text = text.strip()
    candidates = [text]
    candidates.extend(re.findall(r"```(?:json)?\s*(.*?)```", text, re.S | re.I))
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    return candidates


def parse_json_object(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse the first JSON object embedded in a raw string, or return None."""
    match = re.search(r"\{[\s\S]*\}", raw or "")
    if not match:
        return None
    parsed = json.loads(match.group(0))
    return parsed if isinstance(parsed, dict) else None


def load_env_file(path: Optional[Path]) -> None:
    """Load key=value pairs from a dotenv file into os.environ via setdefault."""
    if not path or not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


__all__ = [
    "FFMPEG_BIN",
    "SHORT_REDIRECT_MARKERS",
    "download_video_stream",
    "extract_audio_ffmpeg",
    "extract_json_candidates",
    "extract_video_frames",
    "ffmpeg_bin",
    "is_short_redirect_url",
    "load_env_file",
    "parse_json_object",
    "resolve_short_url",
    "slugify",
    "strip_accents",
    "video_duration_sec",
]
