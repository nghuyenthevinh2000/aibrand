"""Step registry and thin Lego adapters wrapping ``loop.viral_analyzer.research`` bricks."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import statistics
from typing import Any, Callable, Dict, List, Optional

from loop.viral_analyzer.research.contracts import (
    ContentItem,
    CreatorRef,
    PipelineState,
    StageResult,
)

StepFn = Callable[[PipelineState, Dict[str, Any]], StageResult]
STEP_REGISTRY: Dict[str, StepFn] = {}


def register_step(name: str, fn: StepFn) -> None:
    """Register or override a named Lego pipeline step."""
    STEP_REGISTRY[name] = fn


def get_step(name: str, registry: Optional[Dict[str, StepFn]] = None) -> StepFn:
    reg = registry if registry is not None else STEP_REGISTRY
    if name not in reg:
        raise KeyError(f"Unknown pipeline step {name!r}; available: {sorted(reg)}")
    return reg[name]


def list_steps(registry: Optional[Dict[str, StepFn]] = None) -> List[str]:
    reg = registry if registry is not None else STEP_REGISTRY
    return sorted(reg.keys())


def _item_from_dict(raw: Dict[str, Any], source: str, default_handle: str = "") -> Optional[ContentItem]:
    url = str(raw.get("url") or "").strip()
    if not url:
        return None
    return ContentItem(
        url=url,
        platform=str(raw.get("platform") or "").lower(),
        handle=str(raw.get("handle") or raw.get("author_handle") or raw.get("author_name") or default_handle),
        title=str(raw.get("title") or raw.get("caption") or ""),
        video_id=str(raw.get("video_id") or raw.get("id") or ""),
        views=int(raw.get("views") or 0),
        followers=int(raw["followers"]) if raw.get("followers") is not None else (
            int(raw["author_followers"]) if raw.get("author_followers") is not None else None
        ),
        likes=int(raw["likes"]) if raw.get("likes") is not None else None,
        comments=int(raw["comments"]) if raw.get("comments") is not None else None,
        shares=int(raw["shares"]) if raw.get("shares") is not None else None,
        published_at=str(raw.get("published_at") or raw.get("post_date") or raw.get("date") or ""),
        format=str(raw.get("format") or raw.get("content_format") or raw.get("activity_type") or ""),
        transcript=str(raw.get("transcript") or ""),
        source=source,
        raw=dict(raw),
    )


def _apply_enrichment(
    items: List[ContentItem],
    creators: List[CreatorRef],
    *,
    stages: Sequence[str],
    max_items: Optional[int] = None,
) -> Tuple[int, bool]:
    """Enrich unfulfilled ContentItems in place; returns (candidates_processed, views_changed)."""
    from loop.viral_analyzer.collect import enrichment

    targets = [it for it in items if not (it.views > 0 and (it.followers or 0) > 0)]
    if max_items is not None and max_items > 0:
        targets = targets[: int(max_items)]
    if not targets:
        return 0, False

    creator_urls = {f"{c.platform}:{c.handle}".lower(): c.url for c in creators if c.url}
    enrich_dicts: List[Dict[str, Any]] = []
    for it in targets:
        aurl = str(it.raw.get("author_url") or creator_urls.get(f"{it.platform}:{it.handle}".lower()) or "")
        enrich_dicts.append({
            "url": it.url,
            "platform": it.platform,
            "author_handle": it.handle,
            "author_url": aurl,
            "author_followers": it.followers,
            "views": it.views,
            "likes": it.likes,
            "comments": it.comments,
            "shares": it.shares,
            "published_at": it.published_at,
        })

    enrichment.enrich_items(
        enrich_dicts,
        stages=tuple(stages),
        stop_when_fulfilled=True,
        max_items=len(enrich_dicts),
    )
    views_changed = False
    for it, d in zip(targets, enrich_dicts):
        nv = int(d.get("views") or 0)
        if nv > 0 and nv != it.views:
            it.views = nv
            views_changed = True
        nf = d.get("author_followers")
        if nf is not None and int(nf) > 0:
            it.followers = int(nf)
        for fld in ("likes", "comments", "shares"):
            if d.get(fld) is not None:
                setattr(it, fld, int(d[fld]))
        if d.get("published_at") and not it.published_at:
            it.published_at = str(d["published_at"])
    return len(enrich_dicts), views_changed


def _step_saved(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.saved import run_saved_research

    return run_saved_research(cfg)


def _step_celebrity(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.collect import platforms
    from loop.viral_analyzer.research.celebrity import (
        CelebrityResearchConfig,
        load_celebrities_config,
        run_celebrity_research,
    )

    celebs = load_celebrities_config(Path(cfg["config"])) if cfg.get("config") else cfg.get("celebrities", [])
    if cfg.get("max_celebrities"):
        celebs = celebs[: int(cfg["max_celebrities"])]
    c_cfg = CelebrityResearchConfig(
        celebrities=celebs,
        platforms=tuple(cfg["platforms"]) if cfg.get("platforms") else ("youtube", "google", "tiktok"),
        window=str(cfg.get("window") or "week"),
        min_views=int(cfg.get("min_views") if cfg.get("min_views") is not None else 100_000),
        max_age_days=cfg.get("max_age_days"),
        max_queries_per_celebrity=int(cfg.get("max_queries_per_celebrity") or 2),
        enrich=bool(cfg.get("enrich", False)),
    )
    res = run_celebrity_research(c_cfg)
    items: List[ContentItem] = []
    creators: List[CreatorRef] = []
    seen_c = set()
    by_celeb: Dict[str, int] = defaultdict(int)
    for a in res.get("activities") or []:
        celeb_name = str(a.get("celebrity") or "")
        if celeb_name:
            by_celeb[celeb_name] += 1
        it = _item_from_dict(a, "celebrity", default_handle=celeb_name)
        if it:
            items.append(it)
        author_url = str(a.get("author_url") or "").strip()
        handle = str(a.get("author_handle") or "").strip()
        if author_url and not handle:
            parsed_handle, canon_url = platforms.social_handle(author_url)
            handle = parsed_handle or handle
            author_url = canon_url or author_url
        if not handle and not author_url:
            handle = str(a.get("author_name") or celeb_name).strip()
        plat = str(a.get("platform") or "").lower()
        key = (plat, (handle or author_url).lower())
        if (handle or author_url) and key not in seen_c:
            seen_c.add(key)
            creators.append(
                CreatorRef(
                    handle=handle,
                    platform=plat,
                    url=author_url,
                    name=str(a.get("author_name") or celeb_name),
                    source="celebrity",
                )
            )

    hits = [{"celebrity": name, "count": cnt} for name, cnt in by_celeb.items() if cnt > 0]
    misses: List[Dict[str, Any]] = [
        {"query": tag, "reason": "empty_search"}
        for tag in (res.get("source_breakdown") or {}).get("empty", [])
    ]
    for c_spec in celebs:
        cname = c_spec.name if hasattr(c_spec, "name") else str(c_spec.get("name") or "")
        if cname and by_celeb.get(cname, 0) == 0:
            misses.append({"celebrity": cname, "reason": "no_activities"})

    enriched_free = 0
    if cfg.get("enrich", True) and items:
        from loop.viral_analyzer.collect import enrichment

        free_stages = cfg.get("enrich_stages") or enrichment.FREE_ENRICH_STAGES
        enriched_free, _ = _apply_enrichment(items, creators, stages=free_stages, max_items=cfg.get("max_enrich"))

    return StageResult(
        stage="celebrity",
        creators=creators,
        items=items,
        metrics={"items": len(items), "creators": len(creators), "enriched_free": enriched_free},
        hits=hits,
        misses=misses,
        errors=[str(e) for e in (res.get("errors") or [])],
    )


def _step_inflow(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.inflow import InflowConfig, load_channels_config, run_inflow_research

    channels_path = cfg.get("channels") or "local/research_db/inflow_research/channels.json"
    channels = load_channels_config(Path(channels_path))
    if cfg.get("topics"):
        allowed = set(cfg["topics"])
        channels = [c for c in channels if c.topic in allowed]
    inf_cfg = InflowConfig(
        channels=channels,
        target_reels=int(cfg.get("limit") or cfg.get("target_reels") or 60),
        headless=bool(cfg.get("headless", True)),
        min_views=int(cfg.get("min_views") or 0),
        max_followers=cfg.get("max_followers"),
        enrich_followers=bool(cfg.get("enrich_followers", False)),
    )
    res = run_inflow_research(
        inf_cfg,
        from_path=Path(cfg["from_path"]) if cfg.get("from_path") else None,
        out_dir=Path(cfg["out"]) if cfg.get("out") else None,
    )
    items: List[ContentItem] = []
    creators: List[CreatorRef] = []
    seen_c = set()
    for r in res.get("matched_reels") or []:
        it = _item_from_dict(r, "inflow")
        if it:
            items.append(it)
        h = str(r.get("author_handle") or "").strip()
        if h and h not in seen_c:
            seen_c.add(h)
            creators.append(
                CreatorRef(
                    handle=h,
                    platform="facebook",
                    url=str(r.get("author_url") or ""),
                    followers=int(r["author_followers"]) if r.get("author_followers") is not None else None,
                    source="inflow",
                )
            )
    hits = [{"url": it.url, "handle": it.handle} for it in items]
    misses: List[Dict[str, Any]] = []
    for ch in res.get("channels") or []:
        if ch.get("status") != "ok" or (ch.get("reel_count") or 0) == 0:
            misses.append({"channel": ch.get("channel_id") or "", "reason": ch.get("error") or "no_reels"})
    total_reels = int(res.get("total_reels") or 0)
    matched_count = int(res.get("matched_count") or len(items))
    if total_reels > matched_count:
        misses.append({"count": total_reels - matched_count, "reason": "filtered_by_thresholds"})

    enriched_free = 0
    if cfg.get("enrich", True) and items:
        from loop.viral_analyzer.collect import enrichment

        free_stages = cfg.get("enrich_stages") or enrichment.FREE_ENRICH_STAGES
        enriched_free, _ = _apply_enrichment(items, creators, stages=free_stages, max_items=cfg.get("max_enrich"))

    return StageResult(
        stage="inflow",
        creators=creators,
        items=items,
        metrics={"items": len(items), "creators": len(creators), "enriched_free": enriched_free},
        artifacts={"run_dir": res.get("run_dir")},
        hits=hits,
        misses=misses,
    )


def _step_keyword_trend_7d(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.keyword_trend_7d import run_keyword_trend_7d

    kw = str(cfg.get("keyword") or "").strip()
    if not kw:
        return StageResult(stage="keyword_trend_7d", errors=["keyword_trend_7d step requires config['keyword']"])
    res = run_keyword_trend_7d(
        kw,
        run_dir=Path(cfg.get("run_dir") or "local/research_db/keyword_trend_7d"),
        geo=cfg.get("geo") or "VN",
        timeframe=str(cfg.get("timeframe") or "7d"),
        engine=str(cfg.get("engine") or "both"),
        max_rounds=int(cfg.get("max_rounds", 2)),
        candidates_per_round=int(cfg.get("candidates_per_round", 10)),
        top_k=int(cfg.get("top_k", 3)),
        min_score=float(cfg.get("min_score", 50.0)),
        min_recent=float(cfg.get("min_recent", 5.0)),
        language=cfg.get("language"),
        agent_id=cfg.get("agent"),
        model=cfg.get("model"),
        agent_mode=cfg.get("agent_mode"),
        candidates=cfg.get("candidates"),
    )
    hits = [
        {"keyword": r["keyword"], "trend_score": r["trend_score"], "status": r["status"], "best_platform": r.get("best_platform")}
        for r in (res.get("evaluated") or [])
        if r["keyword"] in (res.get("trendy_keywords") or [])
    ]
    misses = [
        {"keyword": r["keyword"], "trend_score": r["trend_score"], "reason": r.get("reason", "rejected")}
        for r in (res.get("rejected") or [])
    ]
    return StageResult(
        stage="keyword_trend_7d",
        metrics={
            "rounds_run": res.get("rounds_run", 0),
            "evaluated": len(res.get("evaluated") or []),
            "trendy": len(res.get("trendy_keywords") or []),
            "fallback_used": bool(res.get("fallback_used")),
            "total_ms": (res.get("timings_ms") or {}).get("total_ms", 0.0),
        },
        artifacts={
            "seed_keyword": res.get("seed_keyword"),
            "geo": res.get("geo"),
            "timeframe": res.get("timeframe"),
            "engine": res.get("engine"),
            "trendy_keywords": res.get("trendy_keywords") or [],
            "trendy_by_platform": res.get("trendy_by_platform") or {},
            "queries": res.get("queries") or [],
            "evaluated": res.get("evaluated") or [],
            "rounds_detail": res.get("rounds_detail") or [],
            "fallback_used": bool(res.get("fallback_used")),
            "timings_ms": res.get("timings_ms") or {},
        },
        hits=hits,
        misses=misses,
        errors=list(res.get("errors") or []),
    )


def _step_keyword(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.keyword import run_viral_video_search

    trend_art = (state.stage_outputs.get("keyword_trend_7d") or {}).get("artifacts") or {}
    trend_kws = trend_art.get("trendy_keywords") or []
    kw = str(cfg.get("keyword") or (trend_kws[0] if trend_kws else "") or trend_art.get("seed_keyword") or "").strip()
    if not kw and not cfg.get("platform_queries"):
        return StageResult(stage="keyword", errors=["keyword step requires config['keyword'] or prior keyword_trend_7d"])
    run_dir = Path(cfg.get("run_dir") or "local/app-runs/keyword_research")

    platform_queries: Optional[Dict[str, List[str]]] = cfg.get("platform_queries")
    queries = cfg.get("queries")
    if platform_queries is None and queries is None and trend_art:
        min_trend_score = float(cfg.get("min_trend_score", 50.0))
        max_per_platform = int(cfg.get("max_per_platform", 3))
        platform_queries = {}
        for rec in trend_art.get("evaluated") or []:
            term = str(rec.get("keyword") or "").strip()
            if not term:
                continue
            for plat, pdata in (rec.get("platforms") or {}).items():
                if float((pdata or {}).get("trend_score") or 0.0) > min_trend_score:
                    bucket = platform_queries.setdefault(plat, [])
                    if len(bucket) < max_per_platform and term not in bucket:
                        bucket.append(term)
        if not platform_queries:
            return StageResult(
                stage="keyword",
                creators=[],
                items=[],
                metrics={"items": 0, "creators": 0, "min_trend_score": min_trend_score},
                artifacts={"platform_queries": {}},
                misses=[{"reason": f"no_keywords_above_{min_trend_score}"}],
            )
        if not kw:
            kw = next(iter(next(iter(platform_queries.values()))))

    opts = dict(cfg.get("options") or {})
    if trend_art:
        from loop.viral_analyzer.research.contracts import normalize_time_range

        opts.setdefault("time_range", normalize_time_range(trend_art.get("timeframe"), "7d"))
        opts.setdefault("region", trend_art.get("geo") or "VN")

    if platform_queries is not None:
        res = run_viral_video_search(kw, run_dir, options=opts, platform_queries=platform_queries)
    else:
        resolved_queries = queries or ([kw] if not cfg.get("expand", False) else None)
        res = run_viral_video_search(kw, run_dir, options=opts, queries=resolved_queries)
    items: List[ContentItem] = []
    hits: List[Dict[str, Any]] = []
    misses: List[Dict[str, Any]] = []
    for v in res.get("reels") or res.get("videos") or res.get("results") or []:
        it = _item_from_dict(v, "keyword")
        if it:
            items.append(it)
            hits.append({"key": it.key(), "handle": it.handle})
        else:
            misses.append({"reason": "missing_url_or_handle"})
    if not items and not misses:
        misses.append({"query": kw, "reason": "no_results"})
    enriched_free = 0
    if cfg.get("enrich", True) and items:
        from loop.viral_analyzer.collect import enrichment

        free_stages = cfg.get("enrich_stages") or enrichment.FREE_ENRICH_STAGES
        enriched_free, _ = _apply_enrichment(items, [], stages=free_stages, max_items=cfg.get("max_enrich"))
    return StageResult(stage="keyword", creators=[], items=items, metrics={"items": len(items), "creators": 0, "enriched_free": enriched_free}, artifacts={"keyword": kw, "platform_queries": platform_queries or {}}, hits=hits, misses=misses)


def _step_creator_discovery(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.creator_discovery import discover_creators_from_contents

    kw_art = (state.stage_outputs.get("keyword") or {}).get("artifacts") or {}
    trend_art = (state.stage_outputs.get("keyword_trend_7d") or {}).get("artifacts") or {}
    kw = str(cfg.get("keyword") or kw_art.get("keyword") or trend_art.get("seed_keyword") or "").strip()
    if not kw:
        return StageResult(stage="creator_discovery", errors=["creator_discovery step requires config['keyword'] or prior keyword"])
    contents = cfg.get("contents") if cfg.get("contents") is not None else list(state.items)
    if not contents:
        return StageResult(stage="creator_discovery", creators=[], items=[], metrics={"creators": 0, "items": 0}, misses=[{"reason": "no_contents"}])
    res = discover_creators_from_contents(
        contents,
        kw,
        run_dir=Path(cfg.get("run_dir") or "local/app-runs/creator_discovery"),
        enrich_followers=bool(cfg.get("enrich_followers", True)),
        enrich_top_videos=bool(cfg.get("enrich_top_videos", False)),
        analyze_relevance=bool(cfg.get("analyze_relevance", True)),
        min_relevance_score=int(cfg.get("min_relevance_score", 50)),
        agent_id=cfg.get("agent"),
        model=cfg.get("model"),
        language=cfg.get("language"),
    )
    creators = [
        CreatorRef(
            handle=str(c.get("handle") or c.get("name") or "").strip(),
            platform=str(c.get("platform") or "").lower(),
            url=str(c.get("url") or "").strip(),
            name=str(c.get("name") or c.get("handle") or ""),
            followers=int(c["followers"]) if c.get("followers") else None,
            source="creator_discovery",
            meta={k: c[k] for k in ("relevance", "relevance_score", "top_views", "video_count") if k in c},
        )
        for c in (res.get("creators") or [])
        if isinstance(c, dict) and (c.get("handle") or c.get("url"))
    ]
    hits = [{"handle": c.handle, "platform": c.platform, "followers": c.followers} for c in creators]
    misses = [{"filtered_out_count": res.get("filtered_out_count", 0)}] if res.get("filtered_out_count") else []
    return StageResult(
        stage="creator_discovery",
        creators=creators,
        metrics={"creators": len(creators), "filtered_out": res.get("filtered_out_count", 0)},
        artifacts={"keyword": kw},
        hits=hits,
        misses=misses,
    )


def _step_hashtag(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.hashtag import run_hashtag_research

    kws = cfg.get("keywords") or cfg.get("keyword")
    if not kws:
        return StageResult(stage="hashtag", errors=["hashtag step requires config['keywords']"])
    res = run_hashtag_research(kws, run_dir=Path(cfg["run_dir"]) if cfg.get("run_dir") else None)
    items: List[ContentItem] = []
    creators: List[CreatorRef] = []
    hits: List[Dict[str, Any]] = []
    misses: List[Dict[str, Any]] = []
    for c in res.get("creators") or []:
        h = str(c.get("handle") or c.get("author") or "").strip()
        if h:
            plat = str(c.get("platform") or "").lower()
            creators.append(CreatorRef(handle=h, platform=plat, source="hashtag"))
            hits.append({"key": f"{plat}:{h}".lower(), "handle": h})
        else:
            misses.append({"reason": "missing_url_or_handle"})
    for v in res.get("items") or res.get("videos") or []:
        it = _item_from_dict(v, "hashtag")
        if it:
            items.append(it)
            hits.append({"key": it.key(), "handle": it.handle})
        else:
            misses.append({"reason": "missing_url_or_handle"})
    if not hits and not misses:
        misses.append({"query": str(kws), "reason": "no_results"})
    enriched_free = 0
    if cfg.get("enrich", True) and items:
        from loop.viral_analyzer.collect import enrichment

        free_stages = cfg.get("enrich_stages") or enrichment.FREE_ENRICH_STAGES
        enriched_free, _ = _apply_enrichment(items, creators, stages=free_stages, max_items=cfg.get("max_enrich"))
    return StageResult(stage="hashtag", creators=creators, items=items, metrics={"creators": len(creators), "items": len(items), "enriched_free": enriched_free}, hits=hits, misses=misses)


def _step_content_window(
    state: PipelineState,
    cfg: Dict[str, Any],
    *,
    stage_name: str,
    default_window_hours: int,
) -> StageResult:
    from loop.viral_analyzer.research.content_48h.pipeline import run_content_48h_research

    targets = [
        {"handle": c.handle, "platform": c.platform, "url": c.url, "followers": c.followers}
        for c in state.creators
        if c.url or c.handle
    ]
    if not targets:
        return StageResult(stage=stage_name, metrics={"skipped": "no creators"})
    run_dir = Path(cfg.get("run_dir") or f"local/app-runs/{stage_name}")
    options = dict(cfg.get("options") or {})
    options["window_hours"] = int(cfg.get("window_hours") or options.get("window_hours") or default_window_hours)
    res = run_content_48h_research(targets, run_dir, options)
    items = [it for r in (res.get("reels") or []) if (it := _item_from_dict(r, stage_name)) is not None]
    counts_by_handle: Dict[str, int] = defaultdict(int)
    for it in items:
        counts_by_handle[it.handle.lower()] += 1
    hits: List[Dict[str, Any]] = []
    misses: List[Dict[str, Any]] = []
    for c in state.creators:
        if not (c.url or c.handle):
            continue
        cnt = counts_by_handle.get(c.handle.lower(), 0)
        if cnt > 0:
            hits.append({"handle": c.handle, "platform": c.platform, "items": cnt})
        else:
            misses.append({"handle": c.handle, "platform": c.platform, "reason": "no_videos_returned"})
    return StageResult(
        stage=stage_name,
        items=items,
        metrics={"targets": len(targets), "items": len(items), "window_hours": options["window_hours"]},
        artifacts={"pool_distribution": res.get("pool_distribution")},
        hits=hits,
        misses=misses,
        errors=[str(res["error"])] if res.get("error") else [],
    )


def _step_content_48h(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    return _step_content_window(state, cfg, stage_name="content_48h", default_window_hours=48)


def _step_content_7d(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    return _step_content_window(state, cfg, stage_name="content_7d", default_window_hours=168)


def _step_channel(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.channel.pipeline import run_channel_research

    max_creators = cfg.get("max_creators")
    creators = state.creators[: int(max_creators)] if max_creators else state.creators
    skipped_creators = state.creators[int(max_creators):] if max_creators else []
    if not creators:
        return StageResult(stage="channel", metrics={"skipped": "no creators"})
    items: List[ContentItem] = []
    summaries: List[Dict[str, Any]] = []
    hits: List[Dict[str, Any]] = []
    misses: List[Dict[str, Any]] = [
        {"handle": c.handle, "platform": c.platform, "reason": "exceeded_max_creators"}
        for c in skipped_creators
    ]
    for c in creators:
        target = {"handle": c.handle, "platform": c.platform, "url": c.url}
        res = run_channel_research(target)
        meta = res.get("metadata") or {}
        summaries.append(meta)
        vids = res.get("videos") or []
        added = 0
        for v in vids:
            it = _item_from_dict(v, "channel", default_handle=c.handle)
            if it:
                if not it.platform:
                    it.platform = c.platform
                if it.followers is None:
                    it.followers = c.followers
                items.append(it)
                added += 1
        if added > 0:
            hits.append({"handle": c.handle, "platform": c.platform, "items": added})
        else:
            misses.append({"handle": c.handle, "platform": c.platform, "reason": "no_videos_returned"})
    return StageResult(
        stage="channel",
        items=items,
        metrics={"channels": len(creators), "items": len(items)},
        artifacts={"channel_metadata": summaries},
        hits=hits,
        misses=misses,
    )


def _score_items(items: List[ContentItem], threshold: float, topic: str, classify_fn: Callable[[str, str], str]) -> List[ContentItem]:
    by_creator: Dict[str, List[ContentItem]] = defaultdict(list)
    for it in items:
        by_creator[f"{it.platform}:{it.handle}".lower()].append(it)

    scored: List[ContentItem] = []
    for group_items in by_creator.values():
        views_list = [it.views for it in group_items if it.views > 0]
        median_v = float(statistics.median(views_list)) if views_list else 0.0
        for it in group_items:
            ratio = round(it.views / median_v, 2) if median_v > 0 else 0.0
            it.median_views = median_v
            it.outlier_ratio = ratio
            it.is_outlier = ratio >= threshold
            if not it.format:
                it.format = classify_fn(it.title, str(topic or it.raw.get("topic") or ""))
            scored.append(it)
    scored.sort(key=lambda x: x.outlier_ratio or 0.0, reverse=True)
    return scored


def _step_outlier(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.collect import enrichment
    from loop.viral_analyzer.research.outlier.pipeline import classify_format, run_creators_outlier_analysis

    threshold = float(cfg.get("outlier_ratio") or 3.0)
    topic = str(cfg.get("topic") or "")
    if state.items:
        creator_followers = {
            f"{c.platform}:{c.handle}".lower(): c.followers
            for c in state.creators if c.followers
        }
        for it in state.items:
            if it.followers is None:
                cf = creator_followers.get(f"{it.platform}:{it.handle}".lower())
                if cf:
                    it.followers = cf

        scored = _score_items(state.items, threshold, topic, classify_format)
        enriched_count = 0
        misses: List[Dict[str, Any]] = []

        if cfg.get("enrich", True):
            max_enrich = int(cfg.get("max_enrich") or 0)
            unfulfilled = [
                it for it in scored
                if (it.is_outlier or it.views <= 0)
                and not (it.views > 0 and (it.followers or 0) > 0)
            ]
            unfulfilled.sort(
                key=lambda x: (1 if x.is_outlier else 0, x.outlier_ratio or 0.0, x.views),
                reverse=True,
            )
            if max_enrich > 0:
                targets = unfulfilled[:max_enrich]
                for dropped in unfulfilled[max_enrich:]:
                    misses.append({"url": dropped.url, "handle": dropped.handle, "reason": "exceeded_max_enrich"})
            else:
                targets = unfulfilled
            if targets:
                paid_stages = tuple(
                    cfg.get("enrich_stages")
                    or ("cache", *enrichment.PAID_ENRICH_STAGES)
                )
                enriched_count, views_changed = _apply_enrichment(
                    targets,
                    state.creators,
                    stages=paid_stages,
                    max_items=len(targets),
                )
                for it in targets:
                    missing_fields = [
                        name for name, ok in (("views", it.views > 0), ("followers", (it.followers or 0) > 0))
                        if not ok
                    ]
                    if missing_fields:
                        misses.append({
                            "url": it.url,
                            "handle": it.handle,
                            "reason": "enrichment_unfulfilled",
                            "missing": missing_fields,
                        })
                if views_changed:
                    scored = _score_items(scored, threshold, topic, classify_format)

        hits = [
            {
                "url": it.url,
                "handle": it.handle,
                "ratio": it.outlier_ratio,
                "fulfilled": bool(it.views > 0 and (it.followers or 0) > 0),
            }
            for it in scored if it.is_outlier
        ]
        for it in scored:
            if not it.is_outlier:
                misses.append({
                    "url": it.url,
                    "handle": it.handle,
                    "ratio": it.outlier_ratio,
                    "reason": f"below_{threshold}x",
                })

        outliers_count = len(hits)
        return StageResult(
            stage="outlier",
            items=scored,
            metrics={
                "items": len(scored),
                "outliers": outliers_count,
                "threshold": threshold,
                "enriched_candidates": enriched_count,
            },
            hits=hits,
            misses=misses,
        )

    if cfg.get("creators_db"):
        rep = run_creators_outlier_analysis(
            creators_db=Path(cfg["creators_db"]),
            page_id=cfg.get("page_id"),
            max_age_days=int(cfg.get("max_age_days") or 30),
        )
        items = [it for p in (rep.get("posts") or []) if (it := _item_from_dict(p, "outlier")) is not None]
        return StageResult(stage="outlier", items=items, metrics={"items": len(items), "mode": "standalone_db"})

    return StageResult(stage="outlier", metrics={"skipped": "no items or creators_db"})


def _step_video(state: PipelineState, cfg: Dict[str, Any]) -> StageResult:
    from loop.viral_analyzer.research.video.pipeline import research_reels

    top_n = int(cfg.get("top_n") or 5)
    ranked = sorted(
        state.items,
        key=lambda x: (1 if x.is_outlier else 0, x.outlier_ratio or 0.0, x.views),
        reverse=True,
    )
    pool = ranked[:top_n]
    if not pool:
        return StageResult(stage="video", metrics={"skipped": "no items"})
    reels_in = [
        {"url": it.url, "platform": it.platform, "handle": it.handle, "title": it.title, "views": it.views}
        for it in pool
    ]
    analyzed, err = research_reels(reels_in, sheet_name=str(cfg.get("sheet_name") or "pipeline"))
    enriched: List[ContentItem] = []
    hits: List[Dict[str, Any]] = []
    misses: List[Dict[str, Any]] = [
        {"url": it.url, "handle": it.handle, "reason": "outside_top_n"}
        for it in ranked[top_n:]
    ]
    for src_item, out in zip(pool, analyzed or []):
        src_item.transcript = str(out.get("transcript") or src_item.transcript)
        src_item.analysis = dict(out)
        enriched.append(src_item)
        has_tr = bool(src_item.transcript)
        hits.append({"url": src_item.url, "handle": src_item.handle, "has_transcript": has_tr})
        if not has_tr:
            misses.append({"url": src_item.url, "handle": src_item.handle, "reason": "no_transcript"})
    return StageResult(
        stage="video",
        items=enriched,
        metrics={"analyzed": len(enriched)},
        hits=hits,
        misses=misses,
        errors=[err] if err else [],
    )


for _name, _fn in (
    ("saved", _step_saved),
    ("celebrity", _step_celebrity),
    ("inflow", _step_inflow),
    ("keyword_trend_7d", _step_keyword_trend_7d),
    ("keyword", _step_keyword),
    ("creator_discovery", _step_creator_discovery),
    ("hashtag", _step_hashtag),
    ("content_48h", _step_content_48h),
    ("content_7d", _step_content_7d),
    ("channel", _step_channel),
    ("outlier", _step_outlier),
    ("video", _step_video),
):
    register_step(_name, _fn)
