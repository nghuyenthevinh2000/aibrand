"""Pure-stdlib cross-platform payload normalization primitives and dispatchers."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

CONTAINERS: Tuple[Tuple[str, ...], ...] = (
    ("output", "reels"),
    ("output", "search_item_list"),
    ("output", "item_list"),
    ("output", "aweme_list"),
    ("output", "posts"),
    ("output", "items"),
    ("data", "reels"),
    ("data", "items"),
    ("data", "search_item_list"),
    ("reels",),
    ("items",),
    ("search_item_list",),
    ("item_list",),
    ("data",),
)

METRIC_PATHS: Dict[str, Tuple[str, ...]] = {
    "views": (
        "play_count",
        "view_count",
        "views",
        "playCount",
        "viewCount",
        "video_view_count",
        "statistics.play_count",
        "stats.play_count",
    ),
    "likes": (
        "like_count",
        "digg_count",
        "likes",
        "likeCount",
        "diggCount",
        "statistics.digg_count",
        "stats.digg_count",
    ),
    "comments": (
        "comment_count",
        "comments",
        "commentCount",
        "statistics.comment_count",
        "stats.comment_count",
    ),
    "shares": (
        "share_count",
        "shares",
        "shareCount",
        "statistics.share_count",
        "stats.share_count",
    ),
}


def parse_int(val: Any) -> int:
    """Coerce an int, float, or digit string to int (0 on missing/invalid)."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    if isinstance(val, str):
        digits = re.sub(r"[^\d]", "", val)
        return int(digits) if digits else 0
    return 0


def first_int(*vals: Any) -> Optional[int]:
    """Return first non-None value coerced via parse_int, else None."""
    for val in vals:
        if val is not None:
            return parse_int(val)
    return None


def parse_compact_count(raw: str) -> int:
    """Parse compact human-readable follower/view counts (e.g. '1.2M', '15K', '2TR')."""
    s = (raw or "").strip().upper().replace(" ", "")
    if not s:
        return 0
    mult = 1
    if s.endswith("TR"):
        mult, s = 1_000_000, s[:-2].replace(",", ".")
    elif s.endswith("K") or s.endswith("N"):
        mult, s = 1_000, s[:-1].replace(",", ".")
    elif s.endswith("M"):
        mult, s = 1_000_000, s[:-1].replace(",", ".")
    elif s.endswith("B"):
        mult, s = 1_000_000_000, s[:-1].replace(",", ".")
    else:
        s = s.replace(",", "").replace(".", "")
    try:
        return int(float(s) * mult)
    except ValueError:
        return 0


def dig(item: Any, path: str) -> Any:
    """Safely traverse a dotted key path inside nested dicts."""
    value = item
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def unwrap_item(item: Any) -> Any:
    """Unwrap common provider item wrappers (aweme_info, media, item, post, reel)."""
    if not isinstance(item, dict):
        return item
    for key in ("aweme_info", "media", "item", "post", "reel"):
        inner = item.get(key)
        if isinstance(inner, dict) and inner:
            return inner
    return item


def extract_metric(item: Any, name: str) -> Optional[Union[int, float]]:
    """Extract numeric metric while preserving None for absent values."""
    for path in METRIC_PATHS[name]:
        value = dig(item, path)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            try:
                text = value.replace(",", "").strip()
                return int(text) if text.isdigit() else float(text)
            except ValueError:
                continue
    return None


def raw_media_items(
    response: Any,
    fallback_extractor: Optional[Callable[[Any], List[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Extract ordered provider items across common response containers."""
    for path in CONTAINERS:
        value = dig(response, ".".join(path))
        if isinstance(value, list) and value:
            return [unwrap_item(item) for item in value if isinstance(item, dict)]
    if fallback_extractor is not None:
        return fallback_extractor(response)
    return []


def clean_webvtt(raw: str) -> str:
    """Strip WebVTT headers and cue timestamps into plain text."""
    lines: List[str] = []
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped == "WEBVTT" or stripped.isdigit() or "-->" in stripped:
            continue
        if stripped.startswith(("NOTE", "Kind:", "Language:")):
            continue
        lines.append(stripped)
    return " ".join(lines).strip()


def _first_thumb(*candidates: Any) -> str:
    """Return the first HTTP(S) image URL found across string, dict, or list candidates."""
    for cand in candidates:
        if isinstance(cand, str):
            val = cand.strip()
            if val.startswith(("http://", "https://")):
                return val
        elif isinstance(cand, dict):
            url_list = cand.get("url_list")
            if isinstance(url_list, list) and url_list:
                hit = _first_thumb(*url_list)
                if hit:
                    return hit
            for key in ("url", "src", "original_image_url", "resized_image_url"):
                val = cand.get(key)
                if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
                    return val.strip()
        elif isinstance(cand, list) and cand:
            hit = _first_thumb(*cand)
            if hit:
                return hit
    return ""


def _resolve_fallback(
    platform: str,
    vid: str,
    handle: str = "",
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> str:
    if not vid:
        return ""
    if fallback_url_fn is not None:
        return fallback_url_fn(vid, handle)
    from loop.viral_analyzer.collect.platforms import fallback_video_url

    return fallback_video_url(platform, vid, author_handle=handle)


def normalize_search_serper(
    data: Any,
    query: str,
    platform: str,
    detect_platform_fn: Optional[Callable[[str], str]] = None,
    infer_author_fn: Optional[Callable[[str, str, str], Tuple[str, str]]] = None,
) -> List[Dict[str, Any]]:
    if detect_platform_fn is None:
        from loop.viral_analyzer.collect.platforms import detect_platform as detect_platform_fn
    items = data.get("videos") or data.get("organic") or data.get("images") or (data if isinstance(data, list) else [])
    out: List[Dict[str, Any]] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        url = str(v.get("link") or v.get("url") or "")
        if not url:
            continue
        real_platform = detect_platform_fn(url)
        if real_platform not in {"youtube", "tiktok", "instagram", "facebook"}:
            if platform in {"youtube", "tiktok", "instagram", "facebook"}:
                real_platform = platform
            else:
                continue
        author_name = str(v.get("channel") or v.get("source") or "")
        author_handle, author_url = (
            infer_author_fn(url, real_platform, author_name)
            if infer_author_fn is not None
            else (author_name, "")
        )
        thumb = _first_thumb(v.get("imageUrl"), v.get("thumbnailUrl"), v.get("thumbnail"))
        out.append({
            "video_id": str(v.get("videoId") or ""),
            "title": str(v.get("title") or ""),
            "url": url,
            "reel_url": url,
            "video_url": str(v.get("videoUrl") or ""),
            "thumbnail_url": thumb,
            "views": parse_int(v.get("views")),
            "likes": 0,
            "comments": 0,
            "shares": 0,
            "duration": str(v.get("duration") or ""),
            "author_name": author_name or author_handle,
            "author_handle": author_handle or author_name,
            "author_url": author_url,
            "platform": real_platform,
            "matched_query": query,
            "creation_time": v.get("date") or "",
            "published_time": v.get("date") or "",
            "snippet": str(v.get("snippet") or ""),
        })
    return out


def extract_transcript_text(data: Any, platform: str) -> Optional[str]:
    """Normalize provider transcript payloads for Facebook, YouTube, TikTok, and Instagram."""
    if not isinstance(data, dict):
        return None
    if platform == "youtube":
        from loop.viral_analyzer.collect.youtube.video import extract_transcript

        return extract_transcript(data)
    if platform == "tiktok":
        from loop.viral_analyzer.collect.tiktok.video import extract_transcript

        return extract_transcript(data)
    if platform == "instagram":
        from loop.viral_analyzer.collect.instagram.reels import extract_transcript

        return extract_transcript(data)
    from loop.viral_analyzer.collect.facebook.reels import extract_transcript

    return extract_transcript(data)


def normalize_profile_facebook(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.facebook.reels import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_youtube(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.youtube.video import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_tiktok(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.tiktok.video import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_instagram(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.instagram.reels import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_search_youtube(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.youtube.keyword_search import normalize_search

    return normalize_search(data, query, fallback_url_fn=fallback_url_fn)


def normalize_search_fb_ads(data: Any, query: str) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.facebook.keyword_search import normalize_search_ads

    return normalize_search_ads(data, query)


def normalize_search_tiktok(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.tiktok.keyword_search import normalize_search

    return normalize_search(data, query, fallback_url_fn=fallback_url_fn)


def normalize_search_instagram(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.instagram.keyword_search import normalize_search

    return normalize_search(data, query, fallback_url_fn=fallback_url_fn)
