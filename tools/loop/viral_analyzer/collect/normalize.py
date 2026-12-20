"""Pure-stdlib cross-platform payload normalization primitives and dispatchers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, quote, urlparse
import urllib.request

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


_WORD_MULTIPLIERS: Dict[str, int] = {
    "thousand": 1_000,
    "nghìn": 1_000,
    "ngàn": 1_000,
    "million": 1_000_000,
    "triệu": 1_000_000,
    "billion": 1_000_000_000,
    "tỷ": 1_000_000_000,
}


def parse_follower_token(raw: str) -> int:
    """Parse follower count tokens with English/Vietnamese word multipliers or compact suffixes."""
    text = (raw or "").strip().lower()
    if not text:
        return 0
    for word, mult in _WORD_MULTIPLIERS.items():
        if word in text:
            num_m = re.search(r"([0-9]+(?:[.,][0-9]+)*)", text)
            if num_m:
                try:
                    return int(round(float(num_m.group(1).replace(",", ".")) * mult))
                except ValueError:
                    pass
    return parse_compact_count(raw)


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


_OEMBED_CACHE: Dict[str, Tuple[str, str]] = {}


def _infer_serper_author(url: str, real_platform: str, fallback_name: str) -> Tuple[str, str]:
    from loop.viral_analyzer import runtime
    from loop.viral_analyzer.collect import platforms

    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if real_platform == "tiktok" and parts and parts[0].startswith("@"):
        return platforms.social_handle(url)
    if real_platform == "facebook" and parts:
        if parts[0] == "groups" and len(parts) >= 2:
            return fallback_name or f"group_{parts[1]}", f"https://www.facebook.com/groups/{parts[1]}"
        if parts[0] in {"permalink.php", "story.php"}:
            page_id = (parse_qs(parsed.query).get("id") or [""])[0]
            if page_id:
                return fallback_name or f"profile_{page_id}", f"https://www.facebook.com/profile.php?id={page_id}"
        if parts[0] not in {
            "reel", "reels", "watch", "share", "groups", "ads", "events", "permalink.php", "story.php", "video.php",
        }:
            return platforms.social_handle(url)
    if real_platform == "instagram" and parts and parts[0] not in {"reel", "reels", "p", "tv", "stories"}:
        return platforms.social_handle(url)
    if real_platform == "youtube":
        if parts and (parts[0].startswith("@") or parts[0] in {"channel", "c", "user"}):
            return platforms.social_handle(url)
        cached = _OEMBED_CACHE.get(url)
        if cached is not None:
            return cached if cached[1] else (fallback_name, "")
        with runtime.SINGLE_FLIGHT.acquire(f"oembed:{url}"):
            cached = _OEMBED_CACHE.get(url)
            if cached is not None:
                return cached if cached[1] else (fallback_name, "")
            resolved: Tuple[str, str] = ("", "")
            try:
                oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe=':/?=&')}&format=json"
                with urllib.request.urlopen(oembed_url, timeout=3.0) as resp:
                    au = str(json.loads(resp.read().decode("utf-8")).get("author_url") or "")
                    if au:
                        resolved = platforms.social_handle(au)
            except Exception:
                pass
            if len(_OEMBED_CACHE) > 1024:
                _OEMBED_CACHE.clear()
            _OEMBED_CACHE[url] = resolved
            return resolved if resolved[1] else (fallback_name, "")
    return fallback_name, ""


def _resolve_serper_redirects(data: Any) -> Any:
    from loop.viral_analyzer.collect import platforms

    if not isinstance(data, dict):
        return data
    items_key = "videos" if isinstance(data.get("videos"), list) else ("organic" if isinstance(data.get("organic"), list) else None)
    if not items_key:
        return data
    items = data[items_key]
    goto_indices = [
        i for i, item in enumerate(items)
        if isinstance(item, dict) and "google.com/goto" in str(item.get("link") or item.get("url") or "")
    ]
    if not goto_indices:
        return data
    new_items = [dict(item) if isinstance(item, dict) else item for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(goto_indices))) as pool:
        resolved = list(pool.map(
            lambda idx: platforms.resolve_short_url(str(new_items[idx].get("link") or new_items[idx].get("url") or "")),
            goto_indices,
        ))
    for idx, target in zip(goto_indices, resolved):
        if target and target != (new_items[idx].get("link") or new_items[idx].get("url")):
            new_items[idx]["link"] = target
    return {**data, items_key: new_items}


def normalize_search_result(parser_kind: str, data: Any, query: str, platform: str) -> List[Dict[str, Any]]:
    """Dispatch keyword-search payload normalization via PlatformSpec or Serper."""
    from loop.viral_analyzer.collect import platforms

    if data is None:
        return []
    if parser_kind in ("google", "facebook_serper"):
        return normalize_search_serper(
            _resolve_serper_redirects(data),
            query,
            platform,
            detect_platform_fn=platforms.detect_platform,
            infer_author_fn=_infer_serper_author,
        )
    target_plat = "facebook" if parser_kind == "facebook_ads" else (parser_kind if platforms.get_platform(parser_kind) else platform)
    spec = platforms.get_platform(target_plat)
    if spec is not None and spec.normalize_search_fn is not None:
        return spec.normalize_search_fn(data, query)
    return []


def extract_transcript_text(data: Any, platform: str) -> Optional[str]:
    """Normalize provider transcript payloads via PlatformSpec."""
    from loop.viral_analyzer.collect import platforms

    if not isinstance(data, dict):
        return None
    spec = platforms.get_platform(platform) or platforms.get_platform("facebook")
    if spec is not None and spec.extract_transcript_fn is not None:
        return spec.extract_transcript_fn(data)
    return None


def normalize_profile_facebook(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.facebook.content import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_youtube(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.youtube.content import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_tiktok(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.tiktok.content import normalize_profile

    return normalize_profile(data, handle, fallback_url_fn=fallback_url_fn)


def normalize_profile_instagram(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    from loop.viral_analyzer.collect.instagram.content import normalize_profile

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
