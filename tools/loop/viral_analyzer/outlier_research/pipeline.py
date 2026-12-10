"""Core outlier and content supply/demand analysis from DB or live cross-platform search."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import statistics
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from loop.viral_analyzer.normalize import parse_int
from loop.viral_analyzer.platforms import (
    detect_platform,
    social_handle,
)
from loop.viral_analyzer.runtime import atomic_write_json
from loop.viral_analyzer.utils import (
    is_short_redirect_url,
    load_env_file as _load_env_file,
    resolve_short_url,
    slugify,
)

DEFAULT_OUT_PATH = Path("local/outlier_report.json")
DEFAULT_ENV_PATH = Path(
    "/Users/thevinhnguyen/Documents/computer-science/projects/social-content/"
    "projects/aibrand/local/aibrand/.env"
)
DEFAULT_PLATFORMS = ("tiktok", "youtube", "instagram", "facebook")

_FORMAT_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("Comparison / Vs", ("vs", "so sánh", "hay hơn", "thay thế", "killed", "tốt hơn")),
    ("Review / Demo", ("review", "đánh giá", "trải nghiệm", "test", "thử", "hands-on")),
    ("Tutorial / How-To", ("hướng dẫn", "cách", "tutorial", "how to", "setup", "tự làm", "tips", "mẹo")),
    ("Top List / Ranking", ("top ", "những công cụ", "list", "best ", "5 ", "10 ", "3 ")),
    ("AI News / Launch", ("mới ra mắt", "ra mắt", "update", "tin tức", "tin ai", "news", "launch", "vừa ra", "cập nhật", "bản mới")),
    ("Workflow / Case Study", ("workflow", "tự động", "automation", "kiếm tiền", "case study", "quy trình", "agent")),
)


def _norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _extract_handle(url: str) -> str:
    handle, _ = social_handle(url)
    if handle:
        return handle.lstrip("@").lower()
    return urlparse(url or "").path.strip("/").split("/")[-1].lstrip("@").lower()


def _resolve_creator_url(url: str, resolver=resolve_short_url) -> Tuple[str, str, str]:
    """Resolve short/redirect URLs and return (handle, canonical_url, platform), or ('', '', '') if unresolved."""
    cleaned = (url or "").strip()
    if not cleaned:
        return "", "", ""
    resolved = resolver(cleaned) if is_short_redirect_url(cleaned) else cleaned
    if "google.com/goto" in (resolved or "").lower():
        return "", "", ""
    handle, canonical = social_handle(resolved)
    target = canonical or resolved
    plat = detect_platform(target)
    return handle, target, plat


def classify_format(title: str, topic: str) -> str:
    """Classify a video's content format/hook from its title/caption."""
    low = f" {(title or '').lower()} "
    for fmt_name, keywords in _FORMAT_RULES:
        if any(kw in low for kw in keywords):
            return fmt_name
    return f"{topic} (General)"


def score_icp_fit(
    title: str,
    topic: str,
    followers: Optional[int],
    outlier_ratio: Optional[float],
) -> int:
    """Score 1..10 relevance/ICP fit for AI branding & product acquisition."""
    score = 5
    low_title = (title or "").lower()
    topic_tokens = [t for t in re.split(r"\s+", (topic or "").lower()) if len(t) >= 2]
    if any(tok in low_title for tok in topic_tokens) or "ai" in low_title:
        score += 2
    if followers is not None and 0 < followers < 50_000:
        score += 1
    if outlier_ratio is not None and outlier_ratio >= 3.0:
        score += 2
    elif outlier_ratio is not None and outlier_ratio >= 1.5:
        score += 1
    return max(1, min(10, score))


def _parse_week_date(item: Dict[str, Any]) -> Tuple[str, str]:
    raw_ts = item.get("creation_time") or item.get("published_at") or item.get("created_at")
    dt: Optional[datetime] = None
    if raw_ts:
        try:
            dt = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
        except ValueError:
            dt = None
    if dt is None and item.get("timestamp"):
        try:
            dt = datetime.fromtimestamp(float(item["timestamp"]), tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            dt = None
    if dt is None:
        return "", ""
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}", dt.strftime("%Y-%m-%d")


def build_outlier_report(
    profiles: Iterable[Tuple[str, str, str, str, str, str]],
    follower_rows: Iterable[Tuple[str, int]],
    cache_rows: Iterable[Tuple[str, str, str]],
    video_rows: Iterable[Tuple[str, str, str, str, Any, int, int]],
) -> Dict[str, Any]:
    """Compute creator baselines, post outlier scores, and niche supply/demand summary."""
    url_followers: Dict[str, int] = {}
    handle_followers: Dict[str, int] = {}
    for prof_url, followers in follower_rows:
        if followers is None or int(followers) <= 0:
            continue
        nu = _norm_url(prof_url)
        if nu:
            url_followers[nu] = int(followers)
            eh = _extract_handle(prof_url)
            if eh:
                handle_followers[eh] = int(followers)

    handle_median: Dict[str, int] = {}
    handle_updated: Dict[str, str] = {}
    for handle, reels_json, updated_at in cache_rows:
        try:
            items = json.loads(reels_json)
            views = [
                int(it["view_count"])
                for it in items
                if it.get("view_count") is not None and int(it["view_count"]) > 0
            ]
            if views:
                handle_median[handle.lower()] = round(statistics.median(views))
                handle_updated[handle.lower()] = (updated_at or "")[:10]
        except Exception:
            continue

    video_list = list(video_rows)
    video_views_by_handle: Dict[str, List[int]] = {}
    for _plat, author, _url, _title, _dt, views, _shares in video_list:
        if views and int(views) > 0:
            video_views_by_handle.setdefault(author.lower(), []).append(int(views))
    for h, vlist in video_views_by_handle.items():
        if h not in handle_median and vlist:
            handle_median[h] = round(statistics.median(vlist))

    handle_to_niche: Dict[str, str] = {}
    handle_to_followers: Dict[str, Optional[int]] = {}
    niche_map: Dict[str, str] = {}
    watchlist: List[Dict[str, Any]] = []
    matched_followers = 0

    for handle, url, slug, niche_name, name, created_at in profiles:
        key = handle.lower()
        handle_to_niche.setdefault(key, niche_name)
        niche_map[slug] = niche_name
        med = handle_median.get(key)
        fol = (
            url_followers.get(_norm_url(url))
            or handle_followers.get(handle.lstrip("@").lower())
            or handle_followers.get(_extract_handle(url))
        )
        if fol is not None:
            matched_followers += 1
            handle_to_followers.setdefault(key, fol)
        watchlist.append({
            "handle": handle,
            "platform": detect_platform(url).capitalize(),
            "niche": niche_name,
            "topic_slug": slug,
            "followers": fol,
            "baseline_median_views": med,
            "active": True,
            "last_audited": handle_updated.get(key) or (created_at or "")[:10],
            "url": url,
            "name": name,
        })

    watchlist.sort(
        key=lambda r: (
            r["niche"].lower(),
            -(r["baseline_median_views"] if r["baseline_median_views"] is not None else -1),
            r["handle"].lower(),
        )
    )

    posts: List[Dict[str, Any]] = []
    format_counts: Dict[Tuple[str, str], int] = {}
    week_format_counts: Dict[Tuple[str, str], int] = {}
    outliers_3x = 0
    vf_gt_1_count = 0

    for plat, author, url, title, dt, views, shares in video_list:
        if dt:
            iso = dt.isocalendar()
            week = f"{iso.year}-W{iso.week:02d}"
            date_str = dt.strftime("%Y-%m-%d")
        else:
            week, date_str = "", ""
        key = author.lower()
        niche = handle_to_niche.get(key, "Uncategorized")
        fmt = classify_format(title, niche)
        format_counts[(fmt, niche)] = format_counts.get((fmt, niche), 0) + 1
        if week:
            wf = (week, fmt)
            week_format_counts[wf] = week_format_counts.get(wf, 0) + 1

        fol = handle_to_followers.get(key)
        med = handle_median.get(key)
        v_int = int(views)
        s_int = int(shares or 0)
        outlier_ratio = round(v_int / med, 2) if med else None
        views_per_follower = round(v_int / fol, 2) if fol else None
        is_out = (outlier_ratio >= 3.0) if outlier_ratio is not None else None
        vf_flag = (views_per_follower > 1.0) if views_per_follower is not None else None
        if is_out:
            outliers_3x += 1
        if vf_flag:
            vf_gt_1_count += 1

        posts.append({
            "week": week,
            "date": date_str,
            "handle": author,
            "platform": (plat or "other").capitalize(),
            "format": fmt,
            "niche": niche,
            "url": url,
            "views": v_int,
            "shares": s_int,
            "followers": fol,
            "median_views": med,
            "outlier_ratio": outlier_ratio,
            "views_per_follower": views_per_follower,
            "is_outlier": is_out,
            "vf_gt_1": vf_flag,
            "icp_fit": score_icp_fit(title, niche, fol, outlier_ratio),
            "title": " ".join((title or "").split())[:120],
        })

    niches = [
        {"topic_slug": slug, "niche": name}
        for slug, name in sorted(niche_map.items(), key=lambda x: x[1].lower())
    ]
    formats = [
        {"format": fmt, "niche": niche}
        for (fmt, niche), _ in sorted(format_counts.items(), key=lambda x: -x[1])
    ]
    weekly_pairs = [
        {"week": wk, "format": fmt}
        for (wk, fmt), _ in sorted(week_format_counts.items(), key=lambda x: (x[0][0], -x[1]), reverse=True)[:40]
    ]

    return {
        "watchlist": watchlist,
        "posts": posts,
        "niches": niches,
        "formats": formats,
        "weekly_pairs": weekly_pairs,
        "stats": {
            "watchlist": len(watchlist),
            "followers_matched": matched_followers,
            "posts": len(posts),
            "outliers_3x": outliers_3x,
            "vf_gt_1": vf_gt_1_count,
            "niches": len(niches),
            "formats": len(formats),
            "weekly_pairs": len(weekly_pairs),
        },
    }


def run_topic_outlier_analysis(
    topics: Sequence[str],
    run_dir: Path,
    platforms: Sequence[str] = DEFAULT_PLATFORMS,
    max_creators_per_topic: int = 15,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run live cross-platform search, follower enrichment, profile reel baselines, and outlier scoring."""
    from loop.errors import ErrorAggregator
    from loop.viral_analyzer.glasser import ensure_glasser_env
    from loop.viral_analyzer.keyword_research import collect as kw_collect
    from loop.viral_analyzer.profile_research import collect as prof_collect
    from loop.viral_analyzer.profile_research.config import ViralAnalyzerConfig

    ensure_glasser_env()
    run_dir = Path(run_dir).resolve()
    os.environ["VIRAL_APP_RUNS"] = str(run_dir)
    cache_dir = run_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cfg = ViralAnalyzerConfig()
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    watchlist: List[Dict[str, Any]] = []
    posts: List[Dict[str, Any]] = []
    niches: List[Dict[str, str]] = []
    format_counts: Dict[Tuple[str, str], int] = {}
    week_format_counts: Dict[Tuple[str, str], int] = {}
    matched_followers = 0
    outliers_3x = 0
    vf_gt_1_count = 0

    for topic in topics:
        slug = slugify(topic, default="topic")
        niches.append({"topic_slug": slug, "niche": topic})
        agg = ErrorAggregator(job_id=f"outlier-{slug}")

        # 1. Cross-platform search in parallel
        raw_videos: List[Dict[str, Any]] = []
        seen_urls = set()

        def _search_one(plat: str) -> List[Dict[str, Any]]:
            try:
                items, _src = kw_collect.search_platform(
                    platform=plat,
                    query=topic,
                    cache_dir=cache_dir,
                    aggregator=agg,
                    include_pages=False,
                )
                return items or []
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=min(4, max(1, len(platforms)))) as pool:
            for items in pool.map(_search_one, platforms):
                for v in items:
                    u = str(v.get("url") or v.get("reel_url") or "").strip()
                    if not u or u in seen_urls:
                        continue
                    seen_urls.add(u)
                    raw_videos.append(v)

        # 1b. Resolve any short/redirect URLs (e.g. google.com/goto, vm.tiktok.com, fb.watch)
        redirect_urls = {
            u
            for v in raw_videos
            for u in (
                str(v.get("author_url") or "").strip(),
                str(v.get("url") or v.get("reel_url") or "").strip(),
            )
            if u and _is_short_redirect_url(u)
        }
        resolved_map: Dict[str, Tuple[str, str, str]] = {}
        if redirect_urls:
            with ThreadPoolExecutor(max_workers=8) as pool:
                for raw_u, res in zip(redirect_urls, pool.map(_resolve_creator_url, redirect_urls)):
                    resolved_map[raw_u] = res

        cleaned_videos: List[Dict[str, Any]] = []
        for v in raw_videos:
            v_copy = dict(v)
            raw_vurl = str(v_copy.get("url") or v_copy.get("reel_url") or "").strip()
            if raw_vurl in resolved_map:
                _h, res_vurl, res_plat = resolved_map[raw_vurl]
                if not res_vurl:
                    continue
                v_copy["url"] = res_vurl
                v_copy["reel_url"] = res_vurl
                if res_plat and res_plat != "web":
                    v_copy["platform"] = res_plat

            raw_aurl = str(v_copy.get("author_url") or "").strip()
            if raw_aurl in resolved_map:
                res_handle, res_aurl, res_plat = resolved_map[raw_aurl]
                if not res_aurl:
                    v_copy["author_url"] = ""
                    if str(v_copy.get("author_handle") or "").lower() == "goto":
                        v_copy["author_handle"] = ""
                else:
                    v_copy["author_url"] = res_aurl
                    if not v_copy.get("author_handle") or str(v_copy.get("author_handle")).lower() == "goto":
                        v_copy["author_handle"] = res_handle
                    if res_plat and res_plat != "web":
                        v_copy["platform"] = res_plat
            elif "google.com/goto" in raw_aurl.lower():
                continue
            cleaned_videos.append(v_copy)
        raw_videos = cleaned_videos

        # 2. Group into creators & enrich follower counts
        creators_map: Dict[str, Dict[str, Any]] = {}
        for v in raw_videos:
            c_url = str(v.get("author_url") or "").strip()
            if "google.com/goto" in c_url.lower():
                continue
            c_handle = str(v.get("author_handle") or v.get("author_name") or "").strip()
            c_key = c_url or (f"{v.get('platform')}:{c_handle}" if c_handle else "")
            if not c_key:
                continue
            views_val = parse_int(v.get("views")) or 0
            entry = creators_map.get(c_key)
            if not entry:
                creators_map[c_key] = {
                    "name": v.get("author_name") or c_handle,
                    "handle": c_handle or _extract_handle(c_url),
                    "url": c_url,
                    "platform": str(v.get("platform") or detect_platform(c_url)).lower(),
                    "followers": parse_int(v.get("author_followers")) or 0,
                    "top_views": views_val,
                    "video_count": 1,
                    "top_videos": [{"url": str(v.get("url") or ""), "views": views_val}],
                    "search_views": [views_val] if views_val > 0 else [],
                }
            else:
                entry["video_count"] += 1
                entry["followers"] = max(entry["followers"], parse_int(v.get("author_followers")) or 0)
                entry["top_views"] = max(entry["top_views"], views_val)
                if views_val > 0:
                    entry["search_views"].append(views_val)

        creators = list(creators_map.values())
        if creators:
            try:
                kw_collect._enrich_creator_followers(creators)
            except Exception:
                pass

        # Prioritize <50k followers (>0) first, then remaining by top_views desc
        valid_creators = [c for c in creators if str(c.get("url") or "").startswith("http")]
        small_creators = sorted(
            [c for c in valid_creators if 0 < (parse_int(c.get("followers")) or 0) < 50_000],
            key=lambda c: -c["top_views"],
        )
        other_creators = sorted(
            [c for c in valid_creators if c not in small_creators],
            key=lambda c: -c["top_views"],
        )
        selected = (small_creators + other_creators)[:max_creators_per_topic]

        # 3. Fetch recent reels per selected creator for baseline median views
        creator_reels: Dict[str, List[Dict[str, Any]]] = {}

        def _fetch_creator(c: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
            target = {"handle": c["handle"], "url": c["url"], "platform": c["platform"], "name": c["name"]}
            try:
                reels = prof_collect.fetch_target_reels(target, cfg, cache_dir=cache_dir)
                return c["url"], reels or []
            except Exception:
                return c["url"], []

        with ThreadPoolExecutor(max_workers=4) as pool:
            for c_url, reels in pool.map(_fetch_creator, selected):
                creator_reels[c_url] = reels

        # 4. Build creator baselines + watchlist rows
        baseline_by_key: Dict[str, Optional[int]] = {}
        followers_by_key: Dict[str, Optional[int]] = {}
        for c in valid_creators:
            c_url = c["url"]
            handle = str(c["handle"] or _extract_handle(c_url))
            fol = parse_int(c.get("followers"))
            fol = fol if (fol and fol > 0) else None
            fetched = creator_reels.get(c_url, [])
            reel_views = [
                int(v)
                for r in fetched
                for v in [parse_int(r.get("view_count") or r.get("views"))]
                if v and v > 0
            ]
            all_views = reel_views or c["search_views"]
            med = round(statistics.median(all_views)) if all_views else None

            key = handle.lower()
            baseline_by_key[key] = med
            baseline_by_key[_norm_url(c_url)] = med
            followers_by_key[key] = fol
            followers_by_key[_norm_url(c_url)] = fol
            if fol is not None:
                matched_followers += 1

            watchlist.append({
                "handle": handle,
                "platform": str(c["platform"] or detect_platform(c_url)).capitalize(),
                "niche": topic,
                "topic_slug": slug,
                "followers": fol,
                "baseline_median_views": med,
                "active": True,
                "last_audited": today_str,
                "url": c_url,
                "name": c.get("name") or handle,
            })

        # 5. Merge search videos + fetched creator reels and score outliers
        merged_items: List[Dict[str, Any]] = []
        merged_urls = set()

        for v in raw_videos:
            u = str(v.get("url") or v.get("reel_url") or "").strip()
            views_val = parse_int(v.get("views")) or 0
            if not u or u in merged_urls or views_val <= 0:
                continue
            merged_urls.add(u)
            merged_items.append(v)

        for c in selected:
            c_url = c["url"]
            for r in creator_reels.get(c_url, []):
                u = str(r.get("url") or r.get("reel_url") or "").strip()
                views_val = parse_int(r.get("view_count") or r.get("views")) or 0
                if not u or u in merged_urls or views_val <= 0:
                    continue
                merged_urls.add(u)
                merged_items.append({
                    **r,
                    "url": u,
                    "views": views_val,
                    "author_handle": c["handle"],
                    "author_url": c_url,
                    "platform": r.get("platform") or c["platform"],
                    "title": r.get("title") or r.get("description") or "",
                })

        for item in merged_items:
            u = str(item.get("url") or item.get("reel_url") or "").strip()
            views_val = parse_int(item.get("views") or item.get("view_count")) or 0
            if not u or views_val <= 0:
                continue
            author = str(item.get("author_handle") or item.get("author_name") or _extract_handle(str(item.get("author_url") or "")) or "unknown")
            a_url = _norm_url(str(item.get("author_url") or ""))
            fol = followers_by_key.get(a_url) or followers_by_key.get(author.lower()) or parse_int(item.get("author_followers"))
            fol = fol if (fol and fol > 0) else None
            med = baseline_by_key.get(a_url) or baseline_by_key.get(author.lower())

            shares_val = (parse_int(item.get("shares")) or 0) + (parse_int(item.get("saves")) or 0)
            title = " ".join(str(item.get("title") or item.get("description") or "").split())[:120]
            fmt = classify_format(title, topic)
            week, date_str = _parse_week_date(item)

            format_counts[(fmt, topic)] = format_counts.get((fmt, topic), 0) + 1
            if week:
                wf = (week, fmt)
                week_format_counts[wf] = week_format_counts.get(wf, 0) + 1

            outlier_ratio = round(views_val / med, 2) if med else None
            views_per_follower = round(views_val / fol, 2) if fol else None
            is_out = (outlier_ratio >= 3.0) if outlier_ratio is not None else None
            vf_flag = (views_per_follower > 1.0) if views_per_follower is not None else None
            if is_out:
                outliers_3x += 1
            if vf_flag:
                vf_gt_1_count += 1

            posts.append({
                "week": week,
                "date": date_str,
                "handle": author,
                "platform": str(item.get("platform") or detect_platform(u)).capitalize(),
                "format": fmt,
                "niche": topic,
                "url": u,
                "views": views_val,
                "shares": shares_val,
                "followers": fol,
                "median_views": med,
                "outlier_ratio": outlier_ratio,
                "views_per_follower": views_per_follower,
                "is_outlier": is_out,
                "vf_gt_1": vf_flag,
                "icp_fit": score_icp_fit(title, topic, fol, outlier_ratio),
                "title": title,
            })

    watchlist.sort(
        key=lambda r: (
            r["niche"].lower(),
            -(r["baseline_median_views"] if r["baseline_median_views"] is not None else -1),
            r["handle"].lower(),
        )
    )
    posts.sort(
        key=lambda p: (
            -(p["outlier_ratio"] if p["outlier_ratio"] is not None else -1.0),
            -p["views"],
        )
    )

    formats = [
        {"format": fmt, "niche": niche}
        for (fmt, niche), _ in sorted(format_counts.items(), key=lambda x: -x[1])
    ]
    weekly_pairs = [
        {"week": wk, "format": fmt}
        for (wk, fmt), _ in sorted(week_format_counts.items(), key=lambda x: (x[0][0], -x[1]), reverse=True)[:40]
    ]

    report = {
        "watchlist": watchlist,
        "posts": posts,
        "niches": niches,
        "formats": formats,
        "weekly_pairs": weekly_pairs,
        "stats": {
            "watchlist": len(watchlist),
            "followers_matched": matched_followers,
            "posts": len(posts),
            "outliers_3x": outliers_3x,
            "vf_gt_1": vf_gt_1_count,
            "niches": len(niches),
            "formats": len(formats),
            "weekly_pairs": len(weekly_pairs),
        },
    }
    if out_path is not None:
        atomic_write_json(out_path, report)
    return report


def run_outlier_pipeline(dsn: str, out_path: Optional[Path] = None) -> Dict[str, Any]:
    """Query Postgres `aibrand` DB, build outlier report, and optionally write JSON."""
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (LOWER(p.handle), p.topic_slug)
                       p.handle, p.url, p.topic_slug,
                       COALESCE(t.name, p.topic_slug) AS niche_name,
                       p.name, p.created_at
                FROM profiles p
                LEFT JOIN topics t ON p.user_id = t.user_id AND p.topic_slug = t.slug
                ORDER BY LOWER(p.handle), p.topic_slug, p.id DESC
                """
            )
            profiles = cur.fetchall()

            cur.execute(
                """
                SELECT profile_url, reel_count AS followers
                FROM profile_cache
                WHERE handle LIKE 'followers:%' AND reel_count IS NOT NULL AND reel_count > 0
                """
            )
            follower_rows = cur.fetchall()

            cur.execute("SELECT handle, reels_json, updated_at FROM profile_cache WHERE status='ok' AND reel_count > 0")
            cache_rows = cur.fetchall()

            cur.execute(
                """
                SELECT v.platform, v.author_handle, v.url, COALESCE(v.title, ''),
                       COALESCE(v.published_at, v.first_seen_at),
                       ms.views, ms.shares
                FROM videos v
                JOIN LATERAL (
                    SELECT views, shares
                    FROM metric_snapshots m
                    WHERE m.video_id = v.id OR m.video_id = v.video_id
                    ORDER BY m.timestamp DESC
                    LIMIT 1
                ) ms ON TRUE
                WHERE ms.views > 0
                ORDER BY COALESCE(v.published_at, v.first_seen_at) DESC NULLS LAST, ms.views DESC
                """
            )
            video_rows = cur.fetchall()

    report = build_outlier_report(profiles, follower_rows, cache_rows, video_rows)
    if out_path is not None:
        atomic_write_json(out_path, report)
    return report


def _self_test() -> None:
    from datetime import timezone as tz

    assert classify_format("So sánh Claude vs ChatGPT", "Thông tin AI") == "Comparison / Vs"
    assert classify_format("Review công cụ AI làm video", "Review sản phẩm AI") == "Review / Demo"
    assert classify_format("Hướng dẫn tự động hóa workflow", "Thông tin AI") == "Tutorial / How-To"
    assert score_icp_fit("Review AI tool", "Review sản phẩm AI", 12000, 4.5) == 10
    assert _resolve_creator_url("https://www.google.com/goto?url=abc", resolver=lambda u: u) == ("", "", "")
    assert _resolve_creator_url("https://www.facebook.com/AutovisAi/videos/123/", resolver=lambda u: u) == (
        "AutovisAi",
        "https://www.facebook.com/AutovisAi",
        "facebook",
    )

    report = build_outlier_report(
        profiles=[("alice", "https://www.instagram.com/alice/", "ai", "AI Tools", "Alice", "2026-12-01")],
        follower_rows=[("https://www.instagram.com/alice", 10000)],
        cache_rows=[("alice", json.dumps([{"view_count": 2000}, {"view_count": 4000}]), "2026-12-07T00:00:00Z")],
        video_rows=[("instagram", "alice", "https://www.instagram.com/reel/1", "Review AI tool", datetime(2026, 12, 8, tzinfo=tz.utc), 50000, 120)],
    )
    assert report["stats"]["watchlist"] == 1 and report["stats"]["outliers_3x"] == 1 and report["stats"]["vf_gt_1"] == 1
    assert report["posts"][0]["format"] == "Review / Demo"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run outlier & supply/demand pipeline from live topics or aibrand DB")
    parser.add_argument("--topics", nargs="+", help="Topics to discover and analyze live")
    parser.add_argument("--platforms", default=",".join(DEFAULT_PLATFORMS), help="Comma-separated platforms")
    parser.add_argument("--run-dir", type=Path, default=Path("local/outlier-runs"), help="Cache/run directory")
    parser.add_argument("--max-creators-per-topic", type=int, default=15, help="Max creators to scrape per topic")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH, help="Optional .env file for Glasser/DB keys")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="Output report JSON path")
    parser.add_argument("--dsn", default="", help="Postgres DSN (defaults to DATABASE_URL env)")
    parser.add_argument("--self-test", action="store_true", help="Run offline assert check and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        _self_test()
        print("pipeline self-test passed")
        return 0

    _load_env_file(args.env_file)

    if args.topics:
        plat_list = tuple(p.strip().lower() for p in args.platforms.split(",") if p.strip()) or DEFAULT_PLATFORMS
        report = run_topic_outlier_analysis(
            topics=args.topics,
            run_dir=args.run_dir,
            platforms=plat_list,
            max_creators_per_topic=args.max_creators_per_topic,
            out_path=args.out,
        )
        print(json.dumps({"out": str(args.out), **report["stats"]}))
        return 0

    dsn = args.dsn or os.environ.get("DATABASE_URL", "")
    if not dsn:
        parser.error("Provide --topics or --dsn / DATABASE_URL")

    report = run_outlier_pipeline(dsn, args.out)
    print(json.dumps({"out": str(args.out), **report["stats"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
