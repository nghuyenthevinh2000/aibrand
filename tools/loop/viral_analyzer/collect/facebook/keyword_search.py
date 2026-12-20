"""Facebook keyword & Ad Library search collection via Glasser (Serper + ScrapeCreators)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator, handle_glasser_error
from loop.viral_analyzer import glasser, runtime
from loop.viral_analyzer.collect import normalize


def default_search_queries(query: str) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    return [
        ("serper", "/videos", 2, {"q": f'site:facebook.com "{query}"', "gl": "vn", "hl": "vi"}, "facebook_serper"),
        ("serper", "/search", 2, {"q": f'site:facebook.com "{query}"', "gl": "vn", "hl": "vi", "num": 20}, "facebook_serper"),
        ("serper", "/images", 2, {"q": f'site:facebook.com "{query}"', "gl": "vn", "hl": "vi", "num": 20}, "facebook_serper"),
        ("scrapecreators", "/v1/facebook/adLibrary/search/ads", 4, {"query": query, "media_type": "ALL", "search_type": "keyword_exact_phrase"}, "facebook_ads"),
    ]


def normalize_search_ads(data: Any, query: str) -> List[Dict[str, Any]]:
    items = data.get("results") or data.get("searchResults") or data.get("data") or (data if isinstance(data, list) else [])
    out: List[Dict[str, Any]] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        snap = v.get("snapshot") if isinstance(v.get("snapshot"), dict) else {}
        videos = snap.get("videos") if isinstance(snap.get("videos"), list) else []
        first_vid = videos[0] if videos and isinstance(videos[0], dict) else {}
        vid = str(v.get("ad_archive_id") or v.get("id") or "")
        url = str(v.get("url") or (f"https://www.facebook.com/ads/library/?id={vid}" if vid else ""))
        if not url:
            continue
        body = snap.get("body") if isinstance(snap.get("body"), dict) else {}
        title = str(snap.get("title") or body.get("text") or v.get("page_name") or "")[:200]
        author_name = str(snap.get("page_name") or v.get("page_name") or "")
        author_url = str(snap.get("page_profile_uri") or "")
        thumb = normalize._first_thumb(
            first_vid.get("video_preview_image_url"),
            snap.get("images"),
            v.get("image_url"),
        )
        out.append({
            "video_id": vid,
            "title": title,
            "url": url,
            "reel_url": url,
            "video_url": str(first_vid.get("video_hd_url") or first_vid.get("video_sd_url") or ""),
            "thumbnail_url": thumb,
            "views": 0,
            "likes": 0,
            "comments": 0,
            "shares": 0,
            "duration": "",
            "author_name": author_name,
            "author_handle": author_name,
            "author_url": author_url,
            "platform": "facebook",
            "matched_query": query,
        })
    return out


def build_requests(
    query: str,
    *,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    """Build Glasser search requests for Facebook (default or geo/recency-scoped)."""
    if geo_cfg is not None and window_cfg is not None:
        return [(
            "serper",
            "/search",
            2,
            {
                "q": f"site:facebook.com {query}",
                "gl": geo_cfg["gl"],
                "hl": geo_cfg["hl"],
                "num": 10,
                "tbs": window_cfg["serper_tbs"],
            },
            "facebook_serper",
        )]
    return default_search_queries(query)


def fetch_via_glasser(
    query: str,
    *,
    cache_dir: Optional[Path] = None,
    geo_cfg: Optional[Dict[str, Any]] = None,
    window_cfg: Optional[Dict[str, Any]] = None,
    include_pages: bool = True,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Run Facebook keyword search requests via Glasser and return normalized items."""
    from loop.viral_analyzer.keyword_research.collect import _normalize_search_result

    reqs = build_requests(query, geo_cfg=geo_cfg, window_cfg=window_cfg)
    if not reqs:
        return [], None

    run_json = glasser_fn or glasser.run_glasser_json
    videos: List[Dict[str, Any]] = []
    seen_urls = set()
    src: Optional[str] = None
    err: Optional[Exception] = None

    for idx, (provider, endpoint, version, payload, parser_kind) in enumerate(reqs):
        if idx > 0 and not include_pages and (videos or err is not None):
            break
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
            for item in _normalize_search_result(parser_kind, q_data, query, "facebook"):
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
            log(f"[facebook] {err}")
    return videos, src


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Facebook keyword search collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
