"""Channel history acquisition, optional transcript slicing, and monetization link extraction."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.viral_analyzer import collect as shared_collect, runtime
from loop.viral_analyzer.collect import platforms
from loop.viral_analyzer.research.channel import config as ch_config
from loop.viral_analyzer.config import ViralAnalyzerConfig


def fetch_channel_videos(
    target: Dict[str, Any],
    *,
    max_videos: int = ch_config.DEFAULT_MAX_VIDEOS,
    cache_dir: Optional[Path] = None,
    legacy_cache: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Fetch a channel's video list via shared research-agnostic collect.fetch_target_reels."""
    raw_url = str(target.get("url") or "").strip()
    plat = str(target.get("platform") or (platforms.detect_platform(raw_url) if raw_url else "") or "youtube").lower()
    handle = str(target.get("handle") or "").strip()
    if not handle and raw_url:
        try:
            handle, canonical = platforms.social_handle(raw_url)
            raw_url = canonical or raw_url
        except Exception:
            handle = "unknown"
    normalized_target = {
        **target,
        "platform": plat,
        "handle": handle or "unknown",
        "url": raw_url or platforms.default_profile_url(plat, handle or "unknown"),
    }
    cfg = ViralAnalyzerConfig(max_videos=max_videos)
    items = shared_collect.fetch_target_reels(
        normalized_target,
        cfg,
        cache_dir=cache_dir,
        legacy_cache=legacy_cache,
        progress_cb=progress_cb,
        ctx=ctx,
    )
    return normalized_target, items


def fetch_transcript_map(
    videos: List[Dict[str, Any]],
    *,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, str]:
    """Fetch transcripts only for selected videos (bounded top winners + weak videos)."""
    if not videos:
        return {}
    from loop.viral_analyzer.research.video.transcriber import fetch_reel_transcript

    out: Dict[str, str] = {}
    for item in videos:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        try:
            text = fetch_reel_transcript(item, progress_cb=progress_cb)
            if text:
                out[url] = str(text)
        except Exception:
            continue
    return out


def extract_monetization_signals(
    videos: List[Dict[str, Any]],
    channel_bio: str = "",
) -> Dict[str, Any]:
    """Scan channel bio + video descriptions for monetization methods and concrete URLs."""
    methods: Dict[str, List[Dict[str, str]]] = {}
    texts: List[Tuple[str, str, str]] = []
    if channel_bio.strip():
        texts.append(("channel_bio", "", channel_bio))
    for v in videos:
        desc = str(v.get("description") or "")
        if desc.strip():
            texts.append((str(v.get("title") or "")[:80], str(v.get("url") or ""), desc))

    for title, url, text in texts:
        urls = ch_config.URL_RE.findall(text)
        for method, patterns in ch_config.MONETIZATION_PATTERNS.items():
            if any(p.search(text) for p in patterns):
                bucket = methods.setdefault(method, [])
                if len(bucket) < 5:
                    bucket.append({"source": title, "url": url, "sample_links": urls[:2]})

    return {
        "methods_detected": sorted(methods.keys()),
        "evidence": methods,
        "methods_not_found": sorted(set(ch_config.MONETIZATION_PATTERNS.keys()) - set(methods.keys())),
    }
