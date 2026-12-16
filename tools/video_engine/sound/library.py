"""Music library browser, track picker, and loudest-drop window scanner."""

from __future__ import annotations

import os
import random
import re
import subprocess
from pathlib import Path
from typing import Sequence

from tools.video_engine import REPO_ROOT, load_env

DEFAULT_MUSIC_DIR = REPO_ROOT / "local" / "pham-hy-hieu" / "music"
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}


def resolve_music_dir(library_dir: str | Path | None = None) -> Path:
    """Resolve music library directory from arg, MUSIC_LIBRARY_DIR env, or default."""
    load_env()
    if library_dir is not None:
        p = Path(library_dir)
    elif os.environ.get("MUSIC_LIBRARY_DIR"):
        p = Path(os.environ["MUSIC_LIBRARY_DIR"])
        if not p.is_absolute():
            p = REPO_ROOT / p
    else:
        p = DEFAULT_MUSIC_DIR
    return p.resolve()


def list_tracks(
    library_dir: str | Path | None = None,
    query: str | None = None,
) -> list[Path]:
    """Return sorted audio tracks in library_dir matching all query tokens."""
    root = resolve_music_dir(library_dir)
    if not root.is_dir():
        return []
    tokens = [t.lower() for t in (query or "").split() if t.strip()]
    tracks = [
        p
        for p in sorted(root.iterdir(), key=lambda x: x.name.lower())
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    ]
    if not tokens:
        return tracks
    return [p for p in tracks if all(tok in p.stem.lower() for tok in tokens)]


def pick_track(
    library_dir: str | Path | None = None,
    query: str | None = None,
    seed: int | None = None,
    exclude: Sequence[str | Path] | None = None,
) -> Path:
    """Pick one matching track from the music library."""
    root = resolve_music_dir(library_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"Music library directory not found: {root}")
    candidates = list_tracks(root, query=query)
    if exclude:
        excluded = {Path(x).name for x in exclude}
        filtered = [p for p in candidates if p.name not in excluded]
        if filtered:
            candidates = filtered
    if not candidates:
        raise FileNotFoundError(f"No matching audio tracks in {root} for query={query!r}")
    rng = random.Random(seed) if seed is not None else random
    return rng.choice(candidates)


def _probe_duration(track_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(track_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(res.stdout.strip() or 0.0)


def find_loudest_window(
    track_path: str | Path,
    window_sec: float = 15.0,
    step_sec: float = 5.0,
) -> tuple[float, float]:
    """Scan windows with ffmpeg volumedetect and return (best_start_sec, mean_volume_db)."""
    p = Path(track_path)
    if not p.is_file():
        raise FileNotFoundError(f"Audio track not found: {p}")
    duration = _probe_duration(p)
    if duration <= window_sec or window_sec <= 0:
        return 0.0, 0.0

    best_start = 0.0
    best_db = -999.0
    t = 0.0
    while t + window_sec <= duration + 0.01:
        res = subprocess.run(
            [
                "ffmpeg",
                "-ss",
                f"{t:.2f}",
                "-t",
                f"{window_sec:.2f}",
                "-i",
                str(p),
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
        )
        m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", res.stderr)
        if m:
            db = float(m.group(1))
            if db > best_db:
                best_db = db
                best_start = round(t, 2)
        t += max(step_sec, 1.0)
    return best_start, best_db


__all__ = [
    "AUDIO_EXTS",
    "DEFAULT_MUSIC_DIR",
    "find_loudest_window",
    "list_tracks",
    "pick_track",
    "resolve_music_dir",
]
