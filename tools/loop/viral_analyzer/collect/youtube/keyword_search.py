"""YouTube keyword search collection via Glasser ScrapeCreators."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator, handle_glasser_error
from loop.viral_analyzer import glasser, runtime
from loop.viral_analyzer.collect import normalize


def default_search_queries(query: str) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    return [
        ("scrapecreators", "/v1/youtube/search", 4, {"query": f'"{query}"', "sortBy": "popular"}, "youtube"),
    ]


def normalize_search(
    data: Any,
    query: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    items = data.get("videos") or data.get("results") or data.get("items") or (data if isinstance(data, list) else [])
    out: List[Dict[str, Any]] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or v.get("videoId") or "")
        url = str(v.get("url") or v.get("link") or normalize._resolve_fallback("youtube", vid, "", fallback_url_fn))
        if not url:
            continue
        ch = v.get("channel") if isinstance(v.get("channel"), dict) else {}
        author_name = str(ch.get("title") or ch.get("name") or v.get("channelName") or v.get("author") or "")
        raw_handle = str(ch.get("handle") or "").strip().lstrip("/")
        author_handle = (raw_handle or str(ch.get("id") or author_name)).lstrip("@")
        raw_ch_url = str(ch.get("url") or ch.get("link") or v.get("channelUrl") or "")
        if not raw_ch_url:
            if raw_handle:
                path = raw_handle if raw_handle.startswith(("@", "channel/", "c/", "user/")) else f"@{raw_handle}"
                raw_ch_url = f"https://www.youtube.com/{path}"
            elif ch.get("id"):
                raw_ch_url = f"https://www.youtube.com/channel/{ch['id']}"
        author_followers = normalize.parse_int(ch.get("subscriberCount") or ch.get("followers") or v.get("channelFollowers"))
        thumb = normalize._first_thumb(
            v.get("thumbnailUrl"),
            v.get("thumbnail"),
            v.get("thumbnails"),
            f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "",
        )
        out.append({
            "video_id": vid,
            "title": str(v.get("title") or ""),
            "url": url,
            "reel_url": url,
            "video_url": "",
            "thumbnail_url": thumb,
            "views": normalize.parse_int(v.get("viewCountInt") or v.get("views") or v.get("viewCount")),
            "likes": normalize.parse_int(v.get("likes") or v.get("likeCount")),
            "comments": normalize.parse_int(v.get("comments") or v.get("commentCount")),
            "shares": 0,
            "duration": str(v.get("lengthText") or v.get("duration") or ""),
            "author_name": author_name,
            "author_handle": author_handle,
            "author_url": raw_ch_url,
            "author_followers": author_followers,
            "platform": "youtube",
            "matched_query": query,
            "creation_time": v.get("creation_time") or v.get("publishDate") or v.get("publishedTime") or v.get("publishedTimeText") or "",
            "published_time": v.get("publishedTimeText") or v.get("publishedTime") or v.get("publishDate") or "",
        })
    return out


def build_requests(
    query: str,
    *,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    """Build Glasser search requests for YouTube (default or geo/recency-scoped)."""
    if geo_cfg is not None and window_cfg is not None:
        yt_query = query if (" OR " in query or query.startswith('"')) else f'"{query}"'
        return [(
            "scrapecreators",
            "/v1/youtube/search",
            4,
            {
                "query": yt_query,
                "region": geo_cfg["region"],
                "sortBy": "relevance",
                "uploadDate": window_cfg["youtube_upload_date"],
            },
            "youtube",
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
    """Run YouTube keyword search requests via Glasser and return normalized items."""
    from loop.viral_analyzer.keyword_research.collect import _normalize_search_result

    reqs = build_requests(query, geo_cfg=geo_cfg, window_cfg=window_cfg)
    run_json = glasser_fn or glasser.run_glasser_json
    videos: List[Dict[str, Any]] = []
    seen_urls = set()
    src: Optional[str] = None
    err: Optional[Exception] = None

    for provider, endpoint, version, payload, parser_kind in reqs:
        if run_json is glasser.run_glasser_json:
            q_data, q_src, q_err = run_json(
                provider=provider,
                endpoint=endpoint,
                version=version,
                payload=payload,
                cache_dir=cache_dir,
                task_id=task_id,
                sub_action="keyword_search",
                cache_sub_action="keyword_cache",
                ctx=ctx,
            )
        else:
            q_data, q_src, q_err = run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id)
        if q_data is not None:
            for item in _normalize_search_result(parser_kind, q_data, query, "youtube"):
                u = (item.get("url") or "").strip()
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    videos.append(item)
            if q_src == "glasser_api" or src is None:
                src = q_src
        if q_err is not None:
            err = q_err

    if err is not None and not videos:
        if aggregator is not None:
            aggregator.add(handle_glasser_error(err, log=log))
        elif log:
            log(f"[youtube] {err}")
    return videos, src


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch YouTube keyword search collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
