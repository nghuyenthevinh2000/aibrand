"""Pipeline orchestration for cross-platform keyword search and campaign research."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.errors import ErrorAggregator
from loop.viral_analyzer import hashtag_research, profiling, runtime
from loop.viral_analyzer.collect import enrichment, normalize, urls
from loop.viral_analyzer.research.keyword import collect, config
from loop.viral_analyzer.research.keyword.campaign.generate import (
    build_prompt,
    import_response,
)
from loop.viral_analyzer.research.keyword.campaign.scrape import scrape
from loop.viral_analyzer.research.keyword.campaign.verify import (
    build_review_prompt,
    collect_probes,
    history_report,
    plan_probes,
    record_review,
    report_collection,
)

PLATFORMS = config.PLATFORMS
_FALLBACK_EXPANSIONS = config.FALLBACK_EXPANSIONS
_safe_int = normalize.parse_int
_parse_compact_count = normalize.parse_compact_count
_enrich_creator_followers = collect._enrich_creator_followers
_dedup_queries = config.dedup_queries
expand_keyword = collect.expand_keyword
filter_videos_by_relevance = collect.filter_videos_by_relevance
_glasser_run_json = collect._glasser_run_json
_normalize_youtube = normalize.normalize_search_youtube
_normalize_serper_videos = normalize.normalize_search_serper
_normalize_fb_ads = normalize.normalize_search_fb_ads
_normalize_tiktok = normalize.normalize_search_tiktok
_normalize_instagram = normalize.normalize_search_instagram


def search_platform(
    platform: str,
    query: str,
    cache_dir: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    include_pages: bool = True,
    time_range: Optional[str] = None,
    region: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Search one platform using this module's patchable Glasser runner."""
    return collect.search_platform(
        platform=platform,
        query=query,
        cache_dir=cache_dir,
        log=log,
        task_id=task_id,
        aggregator=aggregator,
        glasser_fn=glasser_fn or _glasser_run_json,
        ctx=ctx,
        include_pages=include_pages,
        time_range=time_range,
        region=region,
    )


def run_viral_video_search(
    keyword: str,
    run_dir: Path,
    options: Optional[Dict[str, Any]] = None,
    log: Optional[Callable[[str], None]] = None,
    job_id: str = "",
    aggregator: Optional[ErrorAggregator] = None,
    ctx: Optional[runtime.EngineContext] = None,
    queries: Optional[List[Any]] = None,
    platform_queries: Optional[Dict[str, List[Any]]] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Expand keyword (<=3 terms) unless pre-expanded `queries` or `platform_queries` are given, then search platforms."""
    opts = options or {}
    eng_ctx = ctx or runtime.default_context()
    _log = log or (lambda _msg: None)
    agg = aggregator or ErrorAggregator(job_id=job_id)
    cache_dir = Path(run_dir) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    target_platforms = tuple(opts.get("platforms") or PLATFORMS)

    resolved_queries: List[Dict[str, Any]] = []
    norm_platform_queries: Dict[str, List[Dict[str, str]]] = {}
    if platform_queries is not None:
        union_map: Dict[str, Dict[str, Any]] = {}
        for plat in target_platforms:
            raw_list = platform_queries.get(plat) or []
            per_plat_norm: List[Dict[str, str]] = []
            for idx, item in enumerate(raw_list):
                if isinstance(item, dict):
                    text = str(item.get("text") or "").strip()
                    kind = str(item.get("kind") or ("original" if idx == 0 else "trend_validated")).strip()
                else:
                    text = str(item or "").strip()
                    kind = "original" if idx == 0 else "trend_validated"
                if text:
                    per_plat_norm.append({"kind": kind, "text": text})
            deduped_plat = _dedup_queries(per_plat_norm, limit=3)
            if deduped_plat:
                norm_platform_queries[plat] = deduped_plat
                for q_item in deduped_plat:
                    key = q_item["text"].lower()
                    if key not in union_map:
                        union_map[key] = {"kind": q_item["kind"], "text": q_item["text"], "platforms": [plat]}
                    elif plat not in union_map[key]["platforms"]:
                        union_map[key]["platforms"].append(plat)
        resolved_queries = list(union_map.values())
        if not resolved_queries:
            return {
                "queries": [],
                "platform_queries": {},
                "reels": [],
                "creators": [],
                "source_breakdown": {},
                "error": None,
                "notice": "No platform queries to search.",
                "errors": [],
            }
    elif queries:
        normalized: List[Dict[str, str]] = []
        platforms_by_key: Dict[str, List[str]] = {}
        for idx, item in enumerate(queries):
            if isinstance(item, dict):
                text = str(item.get("text") or "").strip()
                kind = str(item.get("kind") or ("original" if idx == 0 else "expanded")).strip()
                plats = [str(p).strip().lower() for p in (item.get("platforms") or []) if str(p).strip()]
            else:
                text = str(item or "").strip()
                kind = "original" if idx == 0 else "expanded"
                plats = []
            if text:
                normalized.append({"kind": kind, "text": text})
                if plats:
                    platforms_by_key[text.lower()] = plats
        resolved_queries = _dedup_queries(normalized, limit=3)
        for q_item in resolved_queries:
            plats = platforms_by_key.get(q_item["text"].lower())
            if plats:
                q_item["platforms"] = plats
    else:
        expand_kwargs: Dict[str, Any] = {
            "agent_id": opts.get("agent"),
            "model": opts.get("model"),
            "cwd": Path(run_dir),
            "log": _log,
            "language": opts.get("language"),
        }
        if ctx is not None:
            expand_kwargs["ctx"] = eng_ctx
        with profiling.span("keyword", "expand"):
            resolved_queries = expand_keyword(keyword, **expand_kwargs)
    queries = resolved_queries
    if not queries:
        return {
            "queries": [],
            "reels": [],
            "creators": [],
            "source_breakdown": {},
            "error": "Từ khoá tìm kiếm trống.",
            "notice": None,
            "errors": [],
        }

    _log(f"Mở rộng từ khoá '{keyword}' -> {[q['text'] for q in queries]}")
    if on_progress is not None:
        try:
            on_progress({"queries": queries, "creators": [], "reels": [], "source_breakdown": {}})
        except Exception:
            pass

    task_id = opts.get("glasser_task") or os.environ.get("GLASSER_TASK_ID") or None
    all_videos: List[Dict[str, Any]] = []
    seen_urls = set()
    source_breakdown: Dict[str, List[str]] = {"glasser_api": [], "cache": [], "empty": []}

    include_hashtags = bool(opts.get("include_hashtags", True))
    max_hashtags = max(0, int(opts.get("max_hashtags", 3)))
    top_hashtags: List[Dict[str, Any]] = []
    include_pages = bool(opts.get("include_pages", True))
    time_range = opts.get("time_range")
    region = opts.get("region")
    search_kwargs_extra: Dict[str, Any] = {}
    if ctx is not None:
        search_kwargs_extra["ctx"] = eng_ctx
    if time_range:
        search_kwargs_extra["time_range"] = time_range
    if region:
        search_kwargs_extra["region"] = region

    if platform_queries is not None:
        initial_tasks = [
            (q_obj["text"], q_obj.get("kind") or "trend_validated", platform)
            for platform, q_list in norm_platform_queries.items()
            for q_obj in q_list
        ]
    else:
        initial_tasks = [
            (q_obj["text"], q_obj.get("kind") or "original", platform)
            for q_obj in queries
            for platform in target_platforms
            if not q_obj.get("platforms") or platform in q_obj["platforms"]
        ]
    pool_workers = min(eng_ctx.max_workers, (len(initial_tasks) + (1 if include_hashtags and max_hashtags > 0 else 0)) or 1)
    with profiling.span("keyword", "search_fanout"):
        with ThreadPoolExecutor(max_workers=pool_workers) as pool:
            ht_future = None
            if include_hashtags and max_hashtags > 0:
                ht_future = eng_ctx.submit_fn(
                    pool,
                    hashtag_research.run_hashtag_research,
                    keywords=[q["text"] for q in queries],
                    run_dir=run_dir,
                    limit=max(6, max_hashtags),
                    options={
                        "max_keywords": len(queries),
                        "judge_keywords": [queries[0]["text"]],
                        "glasser_task": task_id,
                        "use_db_cache": _glasser_run_json is collect._glasser_run_json,
                    },
                    log=_log,
                    job_id=job_id,
                    aggregator=agg,
                    glasser_fn=_glasser_run_json,
                    ctx=eng_ctx,
                )

            futures = [
                (
                    q_text,
                    platform,
                    eng_ctx.submit_fn(
                        pool,
                        search_platform,
                        platform,
                        q_text,
                        cache_dir=cache_dir,
                        log=_log,
                        task_id=task_id,
                        aggregator=agg,
                        glasser_fn=_glasser_run_json,
                        include_pages=(include_pages and q_kind != "hashtag"),
                        **search_kwargs_extra,
                    ),
                )
                for q_text, q_kind, platform in initial_tasks
            ]

            if ht_future is not None:
                try:
                    ht_res = ht_future.result()
                    top_hashtags = list((ht_res.get("hashtags") or [])[:max_hashtags])
                    existing_keys = {q["text"].lower() for q in queries}
                    hashtag_queries = [
                        {"kind": "hashtag", "text": str(h.get("hashtag") or "").strip()}
                        for h in top_hashtags
                        if str(h.get("hashtag") or "").strip()
                        and str(h.get("hashtag") or "").strip().lower() not in existing_keys
                    ]
                    if hashtag_queries:
                        _log(f"Hashtag viral liên quan: {[q['text'] for q in hashtag_queries]}")
                        queries = _dedup_queries(queries + hashtag_queries, limit=len(queries) + max_hashtags)
                        if on_progress is not None:
                            try:
                                on_progress({"queries": queries, "creators": [], "reels": [], "source_breakdown": {}})
                            except Exception:
                                pass
                        for hq in hashtag_queries:
                            for platform in target_platforms:
                                futures.append((
                                    hq["text"],
                                    platform,
                                    eng_ctx.submit_fn(
                                        pool,
                                        search_platform,
                                        platform,
                                        hq["text"],
                                        cache_dir=cache_dir,
                                        log=_log,
                                        task_id=task_id,
                                        aggregator=agg,
                                        glasser_fn=_glasser_run_json,
                                        include_pages=False,
                                        **search_kwargs_extra,
                                    ),
                                ))
                except Exception as exc:
                    _log(f"Bỏ qua tìm kiếm hashtag nội bộ ({exc}).")

            for q_text, platform, fut in futures:
                vids, src = fut.result()
                tag = f"{platform}:{q_text}"
                if src == "cache":
                    source_breakdown["cache"].append(tag)
                elif src == "glasser_api":
                    source_breakdown["glasser_api"].append(tag)
                else:
                    source_breakdown["empty"].append(tag)

                for v in vids:
                    u = (v.get("url") or "").strip()
                    if not u or u in seen_urls:
                        continue
                    seen_urls.add(u)
                    all_videos.append(v)

    all_videos.sort(key=lambda x: x.get("views", 0), reverse=True)

    if opts.get("resolve_redirects", True) and all_videos:
        with profiling.span("keyword", "resolve_redirects"):
            all_videos = urls.resolve_video_redirects(all_videos, drop_unresolved=False)

    dropped_videos: List[Dict[str, Any]] = []
    if opts.get("filter_relevance", True) and all_videos:
        with profiling.span("keyword", "relevance_filter"):
            all_videos, dropped_videos = filter_videos_by_relevance(
                keyword,
                all_videos,
                log=_log,
            )

    if opts.get("enrich", True) and all_videos:
        stages = tuple(
            opts.get("enrich_stages")
            or (enrichment.ALL_ENRICH_STAGES if opts.get("enrich_paid") else enrichment.FREE_ENRICH_STAGES)
        )
        with profiling.span("keyword", "enrich"):
            try:
                enrichment.enrich_items(
                    all_videos,
                    stages=stages,
                    cache_dir=cache_dir,
                    max_workers=eng_ctx.max_workers,
                )
            except Exception as exc:
                _log(f"Bỏ qua làm giàu dữ liệu video ({exc}).")
        for v in all_videos:
            v["first_post_date"] = _first_post_date(v)

    all_videos.sort(key=lambda x: (_post_year(x), x.get("views", 0)), reverse=True)

    errors = [e.to_dict() for e in agg.all_errors()]
    notice = None if all_videos else f"Không tìm thấy video nào cho từ khoá '{keyword}'."

    return {
        "queries": queries,
        **({"platform_queries": {p: [q["text"] for q in qs] for p, qs in norm_platform_queries.items()}} if platform_queries is not None else {}),
        "hashtags": top_hashtags,
        "reels": all_videos,
        "dropped_count": len(dropped_videos),
        "dropped_reels": dropped_videos,
        "source_breakdown": source_breakdown,
        "error": errors[0]["message"] if (errors and not all_videos) else None,
        "notice": notice,
        "errors": errors,
    }


_VI_MONTH_RE = re.compile(r"^(\d{1,2})\s+thg\s+(\d{1,2}),?\s+(\d{4})$", re.IGNORECASE)
_REL_DATE_RE = re.compile(
    r"(\d+)\s+(giây|phút|giờ|ngày|tuần|tháng|năm|second|minute|hour|day|week|month|year)s?\s+(?:trước|ago)",
    re.IGNORECASE,
)
_UNIT_DAYS = {
    "giây": 0, "second": 0,
    "phút": 0, "minute": 0,
    "giờ": 0, "hour": 0,
    "ngày": 1, "day": 1,
    "tuần": 7, "week": 7,
    "tháng": 30, "month": 30,
    "năm": 365, "year": 365,
}


def _first_post_date(item: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """Normalize a video's first post date to YYYY-MM-DD (or '' if unparseable)."""
    ref = now or datetime.now(timezone.utc)
    for raw in (item.get("first_post_date"), item.get("creation_time"), item.get("timestamp"), item.get("published_time")):
        if raw in (None, ""):
            continue
        if isinstance(raw, (int, float)) and raw > 1_000_000_000:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc).strftime("%Y-%m-%d")
        s = str(raw).strip()
        if s.isdigit() and int(s) > 1_000_000_000:
            return datetime.fromtimestamp(int(s), tz=timezone.utc).strftime("%Y-%m-%d")
        if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
            return s[:10]
        m = _VI_MONTH_RE.match(s)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        m = _REL_DATE_RE.search(s)
        if m:
            days = int(m.group(1)) * _UNIT_DAYS.get(m.group(2).lower(), 0)
            return (ref - timedelta(days=days)).strftime("%Y-%m-%d")
    return ""


def _post_year(item: Dict[str, Any]) -> int:
    """Extract 4-digit post year from normalized first_post_date (0 if missing)."""
    d = str(item.get("first_post_date") or "")
    return int(d[:4]) if len(d) >= 4 and d[:4].isdigit() else 0


def _run_search_cli(args) -> Tuple[Dict[str, Any], Any]:
    platform_list = [p.strip() for p in (args.platforms or "").split(",") if p.strip()]
    result = run_viral_video_search(
        keyword=args.keyword,
        run_dir=Path(args.run_dir),
        options={
            "platforms": platform_list or None,
            "agent": args.agent,
            "model": args.model,
            "include_pages": args.include_pages,
            "filter_relevance": args.filter_relevance,
            "enrich_paid": args.enrich_paid,
        },
        log=lambda msg: print(msg, flush=True),
    )
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": not result.get("error"), "command": "search", **result}, None


def register_search_subparser(commands):
    """Register the `search` subcommand for open cross-platform keyword discovery."""
    search = commands.add_parser(
        "search",
        help="Search viral videos and creators across platforms for a keyword",
    )
    search.add_argument("--keyword", required=True, help="Seed keyword or medical/niche phrase")
    search.add_argument("--run-dir", default="local/keyword-search", help="Directory for cache artifacts")
    search.add_argument("--platforms", help="Comma-separated platforms (default: all 5)")
    search.add_argument("--agent", help="Optional ACP agent ID for keyword expansion")
    search.add_argument("--model", help="Optional ACP model ID")
    search.add_argument("--no-pages", action="store_false", dest="include_pages", default=True, help="Skip Google/Facebook page search")
    search.add_argument("--no-relevance-filter", action="store_false", dest="filter_relevance", default=True, help="Skip Gemini Decisions video relevance filtering")
    search.add_argument("--enrich-paid", action="store_true", default=False, help="Include paid Glasser profile/metrics enrichment stages")
    search.add_argument("--output", help="Optional JSON output path")
    search.set_defaults(command="search", command_func=_run_search_cli)
    return search
