"""Pipeline orchestration, activity classification, recency filtering, and CLI for celebrity_research."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loop.errors import ErrorAggregator
from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import enrichment, platforms
from loop.viral_analyzer.research.celebrity import collect, config
from loop.viral_analyzer.research.outlier.pipeline import _parse_post_dt

_VI_REL_HOURS: Dict[str, float] = {
    "giây": 1 / 3600.0,
    "phút": 1 / 60.0,
    "giờ": 1.0,
    "ngày": 24.0,
    "tuần": 24.0 * 7,
    "tháng": 24.0 * 30,
    "năm": 24.0 * 365,
}
_VI_REL_RE = re.compile(
    r"(\d+)\s+(giây|phút|giờ|ngày|tuần|tháng|năm)\s+trước",
    re.IGNORECASE,
)
_HIGH_SIGNAL_ACTIVITIES = frozenset({"podcast", "conference", "announcement"})


def _parse_activity_dt(item: Dict[str, Any], ref_now: datetime) -> Optional[datetime]:
    """Parse English/ISO/epoch timestamps via outlier_research, plus Vietnamese relative dates."""
    dt = _parse_post_dt(item, now=ref_now)
    if dt is not None:
        return dt
    raw_ts = str(
        item.get("creation_time") or item.get("published_time") or item.get("published_at") or ""
    ).strip()
    if raw_ts:
        m = _VI_REL_RE.search(raw_ts)
        if m:
            unit = m.group(2).lower()
            hours = _VI_REL_HOURS.get(unit)
            if hours is not None:
                return ref_now - timedelta(hours=int(m.group(1)) * hours)
    return None


def classify_activity(title: str, snippet: str = "") -> str:
    """Classify a celebrity video into podcast, conference, announcement, livestream_qa, or appearance."""
    haystack = f" {(title or '').lower()} {(snippet or '').lower()} "
    for activity_type, keywords in config.ACTIVITY_RULES:
        if any(kw in haystack for kw in keywords):
            return activity_type
    return "appearance"


def score_activity(
    views: int,
    age_hours: Optional[float],
    activity_type: str,
    is_official: bool = False,
) -> float:
    """Compute recency-first activity score (higher = newer, higher-signal, more views)."""
    if age_hours is not None:
        recency = 100.0 / (1.0 + max(0.0, age_hours) / 24.0)
    else:
        recency = 25.0
    engagement = min(30.0, math.log10(max(0, int(views)) + 1) * 5.0)
    type_bonus = 15.0 if activity_type in _HIGH_SIGNAL_ACTIVITIES else 0.0
    official_bonus = 10.0 if is_official else 0.0
    return round(recency + engagement + type_bonus + official_bonus, 2)


def _canonical_activity_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    canon = platforms.canonicalize_reel_url(cleaned, resolve_redirects=False)
    if canon:
        return canon[0]
    return cleaned.rstrip("/")


def _resolve_author_identity(raw: Dict[str, Any], plat: str) -> Tuple[str, str]:
    aurl = str(raw.get("author_url") or "").strip()
    ahandle = str(raw.get("author_handle") or "").strip()
    if aurl and not ahandle:
        parsed, canon = platforms.social_handle(aurl)
        ahandle = parsed or ahandle
        aurl = canon or aurl
    ahandle = ahandle.lstrip("@/")
    if not ahandle:
        return "", aurl
    if not aurl:
        if plat == "youtube":
            if ahandle.startswith("UC") and len(ahandle) == 24:
                aurl = f"https://www.youtube.com/channel/{ahandle}"
            else:
                aurl = f"https://www.youtube.com/@{ahandle}"
        elif plat == "tiktok":
            aurl = f"https://www.tiktok.com/@{ahandle}"
        elif plat == "instagram":
            aurl = f"https://www.instagram.com/{ahandle}/"
        elif plat == "facebook":
            aurl = f"https://www.facebook.com/{ahandle}"
    formatted_handle = ahandle if ahandle.startswith("channel/") else f"@{ahandle}"
    return formatted_handle, aurl


def run_celebrity_research(
    cfg: config.CelebrityResearchConfig,
    log: Optional[Callable[[str], None]] = None,
    job_id: str = "",
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    profile_fetch_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Run geo-scoped, time-sensitive celebrity video activity discovery."""
    eng_ctx = ctx or runtime.default_context()
    _log = log or (lambda _msg: None)
    agg = aggregator or ErrorAggregator(job_id=job_id)
    ref_now = now or datetime.now(timezone.utc)
    window_cfg = config.resolve_window(cfg.window, cfg.max_age_days)
    max_age_days = int(window_cfg["max_age_days"])
    cutoff = ref_now - timedelta(days=max_age_days)

    cache_dir = Path(cfg.runs_dir) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    task_id = cfg.glasser_task or os.environ.get("GLASSER_TASK_ID") or None

    if not cfg.celebrities:
        payload: Dict[str, Any] = {
            "generated_at": ref_now.isoformat(),
            "window": window_cfg["window"],
            "max_age_days": max_age_days,
            "summary": {"celebrities": 0, "activities": 0},
            "celebrities": [],
            "activities": [],
            "source_breakdown": {"glasser_api": [], "cache": [], "empty": [], "official_profile": []},
            "errors": [],
        }
        runtime.atomic_write_json(cfg.output_path, payload)
        return payload

    search_tasks: List[Tuple[config.CelebritySpec, str, str, Dict[str, Any]]] = []
    profile_specs: List[config.CelebritySpec] = []
    for spec in cfg.celebrities:
        geo_cfg = config.resolve_geo(spec.geo, gl=spec.gl, hl=spec.hl, region=spec.region)
        target_plats = spec.platforms or cfg.platforms
        queries = collect.build_celebrity_queries(spec, max_queries=cfg.max_queries_per_celebrity)
        for q_obj in queries:
            for plat in target_plats:
                search_tasks.append((spec, q_obj["text"], plat, geo_cfg))
        if cfg.include_profiles and spec.profile_urls:
            profile_specs.append(spec)

    total_tasks = len(search_tasks) + len(profile_specs)
    pool_workers = min(max(1, int(cfg.max_workers)), eng_ctx.max_workers, max(1, total_tasks))

    raw_by_celeb: Dict[str, List[Dict[str, Any]]] = {s.name: [] for s in cfg.celebrities}
    source_breakdown: Dict[str, List[str]] = {
        "glasser_api": [],
        "cache": [],
        "empty": [],
        "official_profile": [],
    }

    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        search_futs = [
            (
                spec.name,
                plat,
                q_text,
                eng_ctx.submit_fn(
                    pool,
                    collect.search_celebrity_platform,
                    plat,
                    q_text,
                    geo_cfg,
                    window_cfg,
                    cache_dir=cache_dir,
                    log=_log,
                    task_id=task_id,
                    aggregator=agg,
                    glasser_fn=glasser_fn,
                    ctx=eng_ctx,
                ),
            )
            for spec, q_text, plat, geo_cfg in search_tasks
        ]
        prof_futs = [
            (
                spec.name,
                eng_ctx.submit_fn(
                    pool,
                    collect.collect_celebrity_profiles,
                    spec,
                    cache_dir=cache_dir,
                    ctx=eng_ctx,
                    profile_fetch_fn=profile_fetch_fn,
                    log=_log,
                ),
            )
            for spec in profile_specs
        ]

        for cname, plat, q_text, fut in search_futs:
            vids, src = fut.result()
            tag = f"{cname}:{plat}:{q_text}"
            if src == "cache":
                source_breakdown["cache"].append(tag)
            elif src == "glasser_api":
                source_breakdown["glasser_api"].append(tag)
            else:
                source_breakdown["empty"].append(tag)
            raw_by_celeb[cname].extend(vids)

        for cname, fut in prof_futs:
            vids = fut.result()
            if vids:
                source_breakdown["official_profile"].append(f"{cname}:{len(vids)}")
                raw_by_celeb[cname].extend(vids)

    all_activities: List[Dict[str, Any]] = []
    seen_global = set()
    celeb_summaries: List[Dict[str, Any]] = []

    for spec in cfg.celebrities:
        geo_cfg = config.resolve_geo(spec.geo, gl=spec.gl, hl=spec.hl, region=spec.region)
        seen_celeb = set()
        celeb_items: List[Dict[str, Any]] = []
        allowed_types = {t.lower() for t in spec.activity_types} if spec.activity_types else None

        for raw in raw_by_celeb.get(spec.name, []):
            canon_url = _canonical_activity_url(str(raw.get("url") or raw.get("reel_url") or ""))
            if not canon_url:
                continue
            dedupe_key = canon_url.lower()
            if dedupe_key in seen_celeb:
                continue

            dt = _parse_activity_dt(raw, ref_now)
            if dt is None and cfg.strict_date:
                continue
            if dt is not None and dt < cutoff:
                continue

            title = str(raw.get("title") or "").strip()
            snippet = str(raw.get("snippet") or "").strip()
            act_type = classify_activity(title, snippet)
            if allowed_types is not None and act_type not in allowed_types:
                continue

            seen_celeb.add(dedupe_key)
            age_hours = round(max(0.0, (ref_now - dt).total_seconds() / 3600.0), 2) if dt is not None else None
            views = int(raw.get("views") or 0)
            is_official = raw.get("source") == "official_profile"
            score = score_activity(views, age_hours, act_type, is_official=is_official)

            plat_val = str(raw.get("platform") or platforms.detect_platform(canon_url))
            author_handle, author_url = _resolve_author_identity(raw, plat_val)

            entry = {
                "celebrity": spec.name,
                "category": spec.category,
                "geo": geo_cfg["geo"],
                "title": title,
                "url": canon_url,
                "platform": plat_val,
                "activity_type": act_type,
                "published_at": dt.isoformat() if dt is not None else None,
                "raw_published": str(raw.get("published_time") or raw.get("creation_time") or ""),
                "timestamp_unknown": dt is None,
                "age_hours": age_hours,
                "views": views,
                "likes": int(raw.get("likes") or 0),
                "comments": int(raw.get("comments") or 0),
                "shares": int(raw.get("shares") or 0),
                "author_name": str(raw.get("author_name") or ""),
                "author_handle": author_handle,
                "author_url": author_url,
                "author_followers": int(raw.get("author_followers") or 0) or None,
                "thumbnail_url": str(raw.get("thumbnail_url") or ""),
                "source": str(raw.get("source") or "search"),
                "matched_query": str(raw.get("matched_query") or ""),
                "score": score,
            }
            celeb_items.append(entry)

        celeb_items.sort(
            key=lambda x: (-x["score"], x["age_hours"] if x["age_hours"] is not None else 1e9, -x["views"])
        )
        celeb_summaries.append({
            "name": spec.name,
            "category": spec.category,
            "geo": geo_cfg["geo"],
            "gl": geo_cfg["gl"],
            "hl": geo_cfg["hl"],
            "region": geo_cfg["region"],
            "activity_count": len(celeb_items),
            "activities": celeb_items,
        })
        for item in celeb_items:
            gkey = (spec.name.lower(), item["url"].lower())
            if gkey not in seen_global:
                seen_global.add(gkey)
                all_activities.append(item)

    if cfg.enrich and all_activities:
        enrich_stages = (
            ("cache", "glasser_profile", "glasser_metrics")
            if glasser_fn is not None
            else ("cache", "html", "html_engagement", "glasser_profile", "glasser_metrics")
        )
        enrichment.enrich_items(
            all_activities,
            stages=enrich_stages,
            min_views=cfg.min_views,
            cache_dir=enrichment.DEFAULT_ENRICHMENT_CACHE_DIR,
            glasser_fn=glasser_fn,
            max_workers=pool_workers,
        )
        for item in all_activities:
            if item.get("age_hours") is None and item.get("published_at"):
                dt_enriched = _parse_activity_dt({"creation_time": item["published_at"]}, ref_now)
                if dt_enriched is not None:
                    item["age_hours"] = round(max(0.0, (ref_now - dt_enriched).total_seconds() / 3600.0), 2)
            item["score"] = score_activity(
                int(item.get("views") or 0),
                item.get("age_hours"),
                str(item.get("activity_type") or "appearance"),
                is_official=item.get("source") == "official_profile",
            )
        for cs in celeb_summaries:
            cs["activities"].sort(
                key=lambda x: (-x["score"], x["age_hours"] if x["age_hours"] is not None else 1e9, -x["views"])
            )

    if cfg.min_views > 0:
        min_v = int(cfg.min_views)
        all_activities = [a for a in all_activities if int(a.get("views") or 0) >= min_v]
        for cs in celeb_summaries:
            cs["activities"] = [a for a in cs["activities"] if int(a.get("views") or 0) >= min_v]
            cs["activity_count"] = len(cs["activities"])

    all_activities.sort(
        key=lambda x: (-x["score"], x["age_hours"] if x["age_hours"] is not None else 1e9, -x["views"])
    )

    payload = {
        "generated_at": ref_now.isoformat(),
        "window": window_cfg["window"],
        "max_age_days": max_age_days,
        "summary": {
            "celebrities": len(celeb_summaries),
            "activities": len(all_activities),
        },
        "celebrities": celeb_summaries,
        "activities": all_activities,
        "source_breakdown": source_breakdown,
        "errors": agg.errors if hasattr(agg, "errors") else [],
    }
    runtime.atomic_write_json(cfg.output_path, payload)
    return payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.research.celebrity",
        description="Time-sensitive, geo-scoped celebrity video activity research.",
    )
    parser.add_argument("--config", type=Path, help="Path to celebrities JSON config file.")
    parser.add_argument(
        "--celebrity",
        action="append",
        default=[],
        help="Celebrity name (repeatable; used when --config is omitted or to append targets).",
    )
    parser.add_argument("--geo", default="global", help="Default geo for --celebrity targets (global, vn, ISO2).")
    parser.add_argument("--window", choices=tuple(config.WINDOW_PRESETS), default="week", help="Recency window.")
    parser.add_argument("--max-age-days", type=int, default=None, help="Explicit max age in days.")
    parser.add_argument(
        "--platforms",
        default=",".join(config.DEFAULT_PLATFORMS),
        help="Comma-separated platforms (youtube,google,tiktok,instagram,facebook).",
    )
    parser.add_argument("--strict-date", action="store_true", help="Drop items without a parseable publish date.")
    parser.add_argument("--no-profiles", action="store_true", help="Skip official profile_urls crawl.")
    parser.add_argument("--no-enrich", action="store_true", help="Skip multi-stage enrichment.")
    parser.add_argument(
        "--min-views",
        type=int,
        default=config.DEFAULT_MIN_VIEWS,
        help="Minimum views threshold after enrichment (default: 100000; 0 to disable).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("local/research_db/celebrity_research/latest.json"),
        help="Output JSON path.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print resolved queries and payloads without calling APIs.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    specs: List[config.CelebritySpec] = []
    if args.config:
        specs.extend(config.load_celebrities_config(args.config))
    for name in args.celebrity or []:
        cleaned = str(name).strip()
        if cleaned:
            specs.append(config.CelebritySpec(name=cleaned, geo=args.geo))

    default_roster = Path("local/research_db/celebrity_research/celebrities.json")
    if not specs and default_roster.exists():
        specs.extend(config.load_celebrities_config(default_roster))

    if not specs:
        parser.error("Provide --config <JSON> or at least one --celebrity <NAME>.")

    plats = tuple(p.strip().lower() for p in args.platforms.split(",") if p.strip())
    for p in plats:
        if p not in config.SUPPORTED_PLATFORMS:
            parser.error(f"Unsupported platform {p!r}; expected one of {config.SUPPORTED_PLATFORMS}.")

    cfg = config.CelebrityResearchConfig(
        celebrities=specs,
        platforms=plats or config.DEFAULT_PLATFORMS,
        window=args.window,
        max_age_days=args.max_age_days,
        strict_date=bool(args.strict_date),
        include_profiles=not bool(args.no_profiles),
        enrich=not bool(args.no_enrich),
        min_views=max(0, int(args.min_views)),
        output_path=args.output,
    )

    if args.dry_run:
        window_cfg = config.resolve_window(cfg.window, cfg.max_age_days)
        plan = []
        for spec in cfg.celebrities:
            geo_cfg = config.resolve_geo(spec.geo, gl=spec.gl, hl=spec.hl, region=spec.region)
            queries = collect.build_celebrity_queries(spec, max_queries=cfg.max_queries_per_celebrity)
            reqs = [
                {
                    "platform": plat,
                    "query": q["text"],
                    "requests": [
                        {"provider": pr, "endpoint": ep, "version": ver, "payload": pl}
                        for pr, ep, ver, pl, _ in collect.build_platform_requests(plat, q["text"], geo_cfg, window_cfg)
                    ],
                }
                for q in queries
                for plat in (spec.platforms or cfg.platforms)
            ]
            plan.append({
                "name": spec.name,
                "category": spec.category,
                "geo": geo_cfg["geo"],
                "gl": geo_cfg["gl"],
                "hl": geo_cfg["hl"],
                "region": geo_cfg["region"],
                "profile_urls": list(spec.profile_urls),
                "searches": reqs,
            })
        print(json.dumps({"window": window_cfg["window"], "max_age_days": window_cfg["max_age_days"], "plan": plan}, ensure_ascii=False, indent=2))
        return 0

    result = run_celebrity_research(cfg, log=lambda msg: print(msg, file=sys.stderr))
    print(json.dumps(result["summary"], ensure_ascii=False))
    return 0
