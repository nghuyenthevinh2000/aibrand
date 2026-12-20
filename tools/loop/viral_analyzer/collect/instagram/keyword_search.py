"""Instagram reels keyword search collection via Glasser ScrapeCreators."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator
from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize


def default_search_queries(query: str) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    return [
        ("scrapecreators", "/v2/instagram/reels/search", 4, {"query": query}, "instagram"),
    ]


def normalize_search(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    items = data.get("reels") or data.get("items") or data.get("data") or (data if isinstance(data, list) else [])
    out: List[Dict[str, Any]] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        code = str(v.get("code") or v.get("shortcode") or "")
        vid = str(v.get("id") or v.get("pk") or code)
        url = str(v.get("url") or normalize._resolve_fallback("instagram", code, "", fallback_url_fn))
        if not url:
            continue
        user = v.get("user") or v.get("owner") or {}
        if not isinstance(user, dict):
            user = {}
        handle = str(user.get("username") or v.get("author_handle") or "").lstrip("@")
        cap = v.get("caption")
        title = str(cap.get("text") if isinstance(cap, dict) else (cap or v.get("title") or ""))[:200]
        img_v2 = v.get("image_versions2") if isinstance(v.get("image_versions2"), dict) else {}
        thumb = normalize._first_thumb(
            v.get("thumbnail_url"),
            v.get("display_url"),
            v.get("cover"),
            img_v2.get("candidates"),
        )
        out.append({
            "video_id": vid,
            "title": title,
            "url": url,
            "reel_url": url,
            "video_url": str(v.get("video_url") or ""),
            "thumbnail_url": thumb,
            "views": normalize.parse_int(v.get("play_count") or v.get("view_count") or v.get("views")),
            "likes": normalize.parse_int(v.get("like_count") or v.get("likes")),
            "comments": normalize.parse_int(v.get("comment_count") or v.get("comments")),
            "shares": 0,
            "duration": str(v.get("video_duration") or v.get("duration") or ""),
            "author_name": str(user.get("full_name") or handle),
            "author_handle": handle,
            "author_url": f"https://www.instagram.com/{handle}/" if handle else "",
            "author_followers": normalize.parse_int(user.get("follower_count") or user.get("followers")),
            "platform": "instagram",
            "matched_query": query,
            "creation_time": v.get("creation_time") or v.get("taken_at") or v.get("taken_at_timestamp") or "",
            "timestamp": v.get("taken_at") or v.get("taken_at_timestamp"),
        })
    return out


def build_requests(
    query: str,
    *,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    """Build Glasser search requests for Instagram Reels (default or recency-scoped)."""
    del geo_cfg
    if window_cfg is not None:
        return [(
            "scrapecreators",
            "/v2/instagram/reels/search",
            4,
            {
                "query": query,
                "date_posted": window_cfg["instagram_date_posted"],
            },
            "instagram",
        )]
    return default_search_queries(query)


def fetch_via_glasser(
    query: str,
    *,
    cache_dir: Optional[Path] = None,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Run Instagram reels keyword search requests via Glasser and return normalized items."""
    from loop.viral_analyzer.collect.glasser_runner import run_keyword_search

    return run_keyword_search(
        "instagram",
        query,
        build_requests(query, geo_cfg=geo_cfg, window_cfg=window_cfg),
        cache_dir=cache_dir,
        log=log,
        task_id=task_id,
        aggregator=aggregator,
        glasser_fn=glasser_fn,
        ctx=ctx,
    )
