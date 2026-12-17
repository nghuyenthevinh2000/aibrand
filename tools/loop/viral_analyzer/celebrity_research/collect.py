"""Collection helpers for time-sensitive, geo-scoped celebrity video discovery."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator, handle_glasser_error
from loop.viral_analyzer import glasser, platforms, runtime
from loop.viral_analyzer.celebrity_research import config
from loop.viral_analyzer.keyword_research.collect import _normalize_search_result
from loop.viral_analyzer.profile_research.collect import fetch_target_reels


def build_celebrity_queries(
    spec: config.CelebritySpec,
    max_queries: int = 2,
) -> List[Dict[str, str]]:
    """Build bounded (<=max_queries) search queries for a celebrity and their geo."""
    if max_queries <= 0:
        return []
    geo_cfg = config.resolve_geo(spec.geo, gl=spec.gl, hl=spec.hl, region=spec.region)
    queries: List[Dict[str, str]] = [{"kind": "name", "text": spec.name}]
    if max_queries == 1:
        return queries

    if spec.activity_types:
        terms = [t for t in spec.activity_types[:4] if t]
    else:
        terms = list(geo_cfg.get("activity_terms") or ())[:4]

    if terms:
        formatted_terms = [f'"{t}"' if " " in t else t for t in terms]
        activity_q = f'"{spec.name}" ({" OR ".join(formatted_terms)})'
    elif spec.aliases:
        activity_q = spec.aliases[0]
    else:
        activity_q = spec.name

    if activity_q.lower() != spec.name.lower():
        queries.append({"kind": "activity", "text": activity_q})
    return queries[:max_queries]


def build_platform_requests(
    platform: str,
    query: str,
    geo_cfg: Dict[str, Any],
    window_cfg: Dict[str, Any],
) -> List[Tuple[str, str, int, Dict[str, Any], str]]:
    """Return Glasser (provider, endpoint, version, payload, parser_kind) specs with geo & recency."""
    plat = (platform or "").strip().lower()
    gl = geo_cfg["gl"]
    hl = geo_cfg["hl"]
    region = geo_cfg["region"]

    if plat == "youtube":
        yt_query = query if (" OR " in query or query.startswith('"')) else f'"{query}"'
        return [(
            "scrapecreators",
            "/v1/youtube/search",
            4,
            {
                "query": yt_query,
                "region": region,
                "sortBy": "relevance",
                "uploadDate": window_cfg["youtube_upload_date"],
            },
            "youtube",
        )]
    if plat == "tiktok":
        return [(
            "scrapecreators",
            "/v1/tiktok/search/keyword",
            4,
            {
                "query": query,
                "region": region,
                "sort_by": "date-posted",
                "date_posted": window_cfg["tiktok_date_posted"],
                "trim": True,
            },
            "tiktok",
        )]
    if plat == "instagram":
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
    if plat == "google":
        # ponytail: serper /videos has additionalProperties=false and does not support tbs;
        # time filtering for /videos relies on post-fetch timestamp checks in pipeline.py.
        return [
            (
                "serper",
                "/videos",
                2,
                {"q": query, "gl": gl, "hl": hl},
                "google",
            ),
            (
                "serper",
                "/search",
                2,
                {
                    "q": f"{query} (site:youtube.com OR site:tiktok.com OR site:facebook.com)",
                    "gl": gl,
                    "hl": hl,
                    "num": 10,
                    "tbs": window_cfg["serper_tbs"],
                },
                "google",
            ),
        ]
    if plat == "facebook":
        return [(
            "serper",
            "/search",
            2,
            {
                "q": f"site:facebook.com {query}",
                "gl": gl,
                "hl": hl,
                "num": 10,
                "tbs": window_cfg["serper_tbs"],
            },
            "facebook_serper",
        )]
    return []


def _glasser_run_json(
    provider: str,
    endpoint: str,
    version: int,
    payload: Dict[str, Any],
    cache_dir: Optional[Path],
    task_id: Optional[str] = None,
    timeout: float = 45.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[Optional[Any], Optional[str], Optional[Exception]]:
    return glasser.run_glasser_json(
        provider=provider,
        endpoint=endpoint,
        version=version,
        payload=payload,
        cache_dir=cache_dir,
        task_id=task_id,
        timeout=timeout,
        sub_action="celebrity_search",
        cache_sub_action="celebrity_cache",
        ctx=ctx,
    )


def search_celebrity_platform(
    platform: str,
    query: str,
    geo_cfg: Dict[str, Any],
    window_cfg: Dict[str, Any],
    cache_dir: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Run geo- and recency-scoped Glasser search requests for one celebrity query & platform."""
    reqs = build_platform_requests(platform, query, geo_cfg, window_cfg)
    if not reqs:
        return [], None

    run_json = glasser_fn or _glasser_run_json

    def _call(provider: str, endpoint: str, version: int, payload: Dict[str, Any]):
        if run_json is _glasser_run_json and ctx is not None:
            return run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id, ctx=ctx)
        return run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id)

    videos: List[Dict[str, Any]] = []
    seen_urls = set()
    src: Optional[str] = None
    err: Optional[Exception] = None

    for provider, endpoint, version, payload, parser_kind in reqs:
        q_data, q_src, q_err = _call(provider, endpoint, version, payload)
        if q_data is not None:
            for item in _normalize_search_result(parser_kind, q_data, query, platform):
                u = (item.get("url") or "").strip()
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    item.setdefault("source", "search")
                    videos.append(item)
            if q_src == "glasser_api" or src is None:
                src = q_src
        if q_err is not None:
            err = q_err

    if err is not None and not videos:
        if aggregator is not None:
            aggregator.add(handle_glasser_error(err, log=log))
        elif log:
            log(f"[{platform}] {err}")
    return videos, src


def collect_celebrity_profiles(
    spec: config.CelebritySpec,
    cache_dir: Optional[Path] = None,
    ctx: Optional[runtime.EngineContext] = None,
    profile_fetch_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    log: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    """Fetch recent videos from any official profile_urls configured for a celebrity."""
    if not spec.profile_urls:
        return []
    fetch_fn = profile_fetch_fn or fetch_target_reels
    dummy_cfg = SimpleNamespace()
    out: List[Dict[str, Any]] = []

    for prof_url in spec.profile_urls:
        plat = platforms.detect_platform(prof_url)
        try:
            reels = fetch_fn(
                {"url": prof_url, "platform": plat},
                dummy_cfg,
                cache_dir=cache_dir,
                ctx=ctx,
            )
        except Exception as exc:
            if log:
                log(f"[{spec.name}] profile crawl failed for {prof_url}: {exc}")
            continue
        for raw in reels or []:
            if not isinstance(raw, dict):
                continue
            url = str(raw.get("url") or raw.get("reel_url") or "").strip()
            if not url:
                continue
            out.append({
                "video_id": str(raw.get("video_id") or ""),
                "title": str(raw.get("title") or raw.get("description") or "").strip(),
                "url": url,
                "reel_url": url,
                "video_url": str(raw.get("video_url") or ""),
                "thumbnail_url": str(raw.get("thumbnail_url") or ""),
                "views": int(raw.get("view_count") or raw.get("views") or 0),
                "likes": int(raw.get("likes") or 0),
                "comments": int(raw.get("comments") or 0),
                "shares": int(raw.get("shares") or 0),
                "duration": str(raw.get("duration") or ""),
                "author_name": spec.name,
                "author_handle": str(raw.get("author_handle") or platforms.social_handle(prof_url)[0]),
                "author_url": prof_url,
                "platform": str(raw.get("platform") or plat),
                "matched_query": spec.name,
                "creation_time": raw.get("creation_time") or raw.get("published_time") or "",
                "timestamp": raw.get("timestamp"),
                "source": "official_profile",
            })
    return out
