"""TikTok video normalization, transcript, HTML engagement, and Glasser collection."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize


def build_profile_query(handle: str, _profile_url: str, _config: Any) -> Tuple[str, str, int, Dict[str, Any]]:
    return "scrapecreators", "/v3/tiktok/profile/videos", 4, {"handle": handle.lstrip("@"), "sort_by": "latest"}


def normalize_profile(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    items = data.get("aweme_list") or data.get("videos") or data.get("reels") or data.get("data") or []
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        v = normalize.unwrap_item(raw)
        vid = str(v.get("aweme_id") or v.get("id") or v.get("video_id") or "")
        author = v.get("author") if isinstance(v.get("author"), dict) else {}
        author_h = str(author.get("unique_id") or v.get("author_handle") or handle).lstrip("@")
        url = str(
            v.get("url")
            or (normalize._resolve_fallback("tiktok", vid, author_h, fallback_url_fn) if author_h and vid else "")
            or v.get("share_url")
            or ""
        )
        if not url and not vid:
            continue
        video_obj = v.get("video") if isinstance(v.get("video"), dict) else {}
        play_addr = video_obj.get("play_addr") if isinstance(video_obj.get("play_addr"), dict) else {}
        url_list = play_addr.get("url_list") if isinstance(play_addr.get("url_list"), list) else []
        video_url = v.get("video_url") or play_addr.get("url") or (url_list[0] if url_list else None)
        stats = v.get("statistics") if isinstance(v.get("statistics"), dict) else {}
        views = normalize.first_int(stats.get("play_count"), v.get("views"), v.get("play_count"), v.get("view_count")) or 0
        likes = normalize.first_int(stats.get("digg_count"), v.get("likes"), v.get("digg_count"))
        comments = normalize.first_int(stats.get("comment_count"), v.get("comments"), v.get("comment_count"))
        shares = normalize.first_int(stats.get("share_count"), v.get("shares"), v.get("share_count"))
        item: Dict[str, Any] = {
            "video_id": vid,
            "url": url,
            "video_url": video_url,
            "view_count": views,
            "description": str(v.get("desc") or v.get("description") or v.get("title") or f"TikTok by @{author_h}"),
            "creation_time": v.get("creation_time") or v.get("create_time_utc"),
            "timestamp": v.get("create_time") or v.get("timestamp"),
            "platform": "tiktok",
        }
        if likes is not None:
            item["likes"] = likes
        if comments is not None:
            item["comments"] = comments
        if shares is not None:
            item["shares"] = shares
        out.append(item)
    return out


def extract_transcript(data: Dict[str, Any]) -> Optional[str]:
    tr = data.get("transcript")
    if isinstance(tr, str) and tr.strip():
        cleaned = normalize.clean_webvtt(tr)
        if cleaned:
            return cleaned
    twt = data.get("transcript_with_timestamp")
    if isinstance(twt, list):
        parts = [
            str(seg.get("text") or "").strip()
            for seg in twt
            if isinstance(seg, dict) and str(seg.get("text") or "").strip()
        ]
        return " ".join(parts) if parts else None
    return None


def parse_engagement_from_html(html: str) -> Dict[str, Any]:
    """Extract views, likes, comments, shares from TikTok video HTML."""
    out: Dict[str, Any] = {}
    if not html:
        return out
    for field, key in (
        ("views", "playCount"),
        ("likes", "diggCount"),
        ("comments", "commentCount"),
        ("shares", "shareCount"),
    ):
        m = re.search(rf'"{key}"\s*:\s*(\d+)', html)
        if m:
            out[field] = int(m.group(1))
    return out


def fetch_via_glasser(
    target_or_url: Any,
    config: Any = None,
    **kwargs: Any,
) -> List[Dict[str, Any]]:
    """Fetch TikTok profile videos via Glasser (with single-flight caching)."""
    from loop.viral_analyzer.collect import fetch_target_reels

    target = dict(target_or_url) if isinstance(target_or_url, dict) else {"url": str(target_or_url)}
    target["platform"] = "tiktok"
    return fetch_target_reels(target, config, **kwargs)


def fetch_via_html(url: str, *, timeout: float = 5.0) -> Dict[str, Any]:
    """Fetch single TikTok video engagement counts via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_item_public_html({"url": url, "platform": "tiktok"}, timeout=timeout)
    return parse_engagement_from_html(html) if html else {}


def fetch_transcript_via_glasser(
    url: str,
    *,
    video_id: Optional[str] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch TikTok video transcript via Glasser ScrapeCreators."""
    from loop.viral_analyzer.video_research.transcriber.glasser import fetch_reel_transcript

    return fetch_reel_transcript(url, video_id=video_id, timeout=timeout, ctx=ctx)


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "html": fetch_via_html,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch TikTok video collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
