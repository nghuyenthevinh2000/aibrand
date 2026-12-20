"""TikTok keyword search collection via Glasser ScrapeCreators."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator
from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize


def default_search_queries(query: str) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    return [
        ("scrapecreators", "/v1/tiktok/search/keyword", 4, {"query": query, "sort_by": "most-liked", "trim": True}, "tiktok"),
    ]


def normalize_search(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    items = (
        data.get("search_item_list")
        or data.get("aweme_list")
        or data.get("videos")
        or data.get("data")
        or (data if isinstance(data, list) else [])
    )
    out: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        v = normalize.unwrap_item(raw)
        vid = str(v.get("aweme_id") or v.get("id") or "")
        author = v.get("author") if isinstance(v.get("author"), dict) else {}
        handle = str(author.get("unique_id") or v.get("author_handle") or "").lstrip("@")
        url = str(v.get("share_url") or v.get("url") or (normalize._resolve_fallback("tiktok", vid, handle, fallback_url_fn) if handle and vid else ""))
        if not url:
            continue
        stats = v.get("statistics") if isinstance(v.get("statistics"), dict) else {}
        video_obj = v.get("video") if isinstance(v.get("video"), dict) else {}
        thumb = normalize._first_thumb(
            video_obj.get("cover"),
            video_obj.get("origin_cover"),
            video_obj.get("dynamic_cover"),
            v.get("cover"),
            v.get("thumbnail"),
        )
        out.append({
            "video_id": vid,
            "title": str(v.get("desc") or v.get("title") or ""),
            "url": url,
            "reel_url": url,
            "video_url": "",
            "thumbnail_url": thumb,
            "views": normalize.parse_int(stats.get("play_count") or v.get("views") or v.get("play_count")),
            "likes": normalize.parse_int(stats.get("digg_count") or v.get("likes") or v.get("digg_count")),
            "comments": normalize.parse_int(stats.get("comment_count") or v.get("comments")),
            "shares": normalize.parse_int(stats.get("share_count") or v.get("shares")),
            "duration": str(v.get("duration") or ""),
            "author_name": str(author.get("nickname") or handle),
            "author_handle": handle,
            "author_url": f"https://www.tiktok.com/@{handle}" if handle else "",
            "author_followers": normalize.parse_int(author.get("follower_count") or author.get("followerCount")),
            "platform": "tiktok",
            "matched_query": query,
            "creation_time": v.get("creation_time") or v.get("create_time_utc") or "",
            "timestamp": v.get("create_time") or v.get("timestamp"),
        })
    return out


def build_requests(
    query: str,
    *,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    """Build Glasser search requests for TikTok (default or geo/recency-scoped)."""
    if geo_cfg is not None and window_cfg is not None:
        return [(
            "scrapecreators",
            "/v1/tiktok/search/keyword",
            4,
            {
                "query": query,
                "region": geo_cfg["region"],
                "sort_by": "date-posted",
                "date_posted": window_cfg["tiktok_date_posted"],
                "trim": True,
            },
            "tiktok",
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
    """Run TikTok keyword search requests via Glasser and return normalized items."""
    from loop.viral_analyzer.collect.glasser_runner import run_keyword_search

    return run_keyword_search(
        "tiktok",
        query,
        build_requests(query, geo_cfg=geo_cfg, window_cfg=window_cfg),
        cache_dir=cache_dir,
        log=log,
        task_id=task_id,
        aggregator=aggregator,
        glasser_fn=glasser_fn,
        ctx=ctx,
    )
