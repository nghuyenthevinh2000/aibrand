"""Core outlier and content supply/demand analysis from DB or live cross-platform search."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import statistics
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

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


_REL_AGE_HOURS = {
    "second": 1 / 3600.0,
    "minute": 1 / 60.0,
    "hour": 1.0,
    "day": 24.0,
    "week": 24.0 * 7,
    "month": 24.0 * 30,
    "year": 24.0 * 365,
}


def _parse_post_dt(item: Dict[str, Any], now: Optional[datetime] = None) -> Optional[datetime]:
    """Parse publish datetime from ISO, relative ('2 weeks ago'), epoch, or TikTok snowflake ID."""
    ref_now = now or datetime.now(timezone.utc)
    raw_ts = item.get("creation_time") or item.get("published_at") or item.get("published_time") or item.get("created_at")
    if raw_ts:
        raw_str = str(raw_ts).strip()
        try:
            dt = datetime.fromisoformat(raw_str.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            m = re.search(r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago", raw_str, re.I)
            if m:
                return ref_now - timedelta(hours=int(m.group(1)) * _REL_AGE_HOURS[m.group(2).lower()])
    if item.get("timestamp"):
        try:
            return datetime.fromtimestamp(float(item["timestamp"]), tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            pass
    url_m = re.search(r"tiktok\.com/@[^/]+/video/(\d{18,20})", str(item.get("url") or item.get("reel_url") or ""))
    if url_m:
        try:
            return datetime.fromtimestamp(int(url_m.group(1)) >> 32, tz=timezone.utc)
        except (ValueError, OSError):
            pass
    return None


def _format_week_date(dt: Optional[datetime]) -> Tuple[str, str]:
    if dt is None:
        return "", ""
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}", dt.strftime("%Y-%m-%d")


def _within_max_age(item: Dict[str, Any], cutoff: Optional[datetime], now: datetime) -> bool:
    if cutoff is None:
        return True
    dt = _parse_post_dt(item, now)
    return dt is None or dt >= cutoff


def _index_followers(follower_rows: Iterable[Tuple[str, int]]) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Index follower counts by normalized profile URL and handle."""
    url_followers: Dict[str, int] = {}
    handle_followers: Dict[str, int] = {}
    for prof_url, followers in follower_rows:
        if followers is None or int(followers) <= 0:
            continue
        nu = _norm_url(prof_url)
        if nu:
            url_followers[nu] = int(followers)
            eh = social_handle(prof_url)[0].lstrip("@").lower()
            if eh and eh != "unknown":
                handle_followers[eh] = int(followers)
    return url_followers, handle_followers


def _index_medians(
    cache_rows: Iterable[Tuple[str, str, str]],
    video_list: Sequence[Tuple[str, str, str, str, Any, int, int]],
) -> Tuple[Dict[str, int], Dict[str, str]]:
    """Compute per-handle baseline median views from profile_cache, falling back to videos."""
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

    video_views_by_handle: Dict[str, List[int]] = {}
    for _plat, author, _url, _title, _dt, views, _shares in video_list:
        if views and int(views) > 0:
            video_views_by_handle.setdefault(author.lower(), []).append(int(views))
    for h, vlist in video_views_by_handle.items():
        if h not in handle_median and vlist:
            handle_median[h] = round(statistics.median(vlist))
    return handle_median, handle_updated


def _build_watchlist(
    profiles: Iterable[Tuple[str, str, str, str, str, str]],
    url_followers: Dict[str, int],
    handle_followers: Dict[str, int],
    handle_median: Dict[str, int],
    handle_updated: Dict[str, str],
) -> Tuple[List[Dict[str, Any]], Dict[str, str], Dict[str, Optional[int]], Dict[str, str], int]:
    """Build watchlist entries and lookup maps from DB profile rows."""
    handle_to_niche: Dict[str, str] = {}
    handle_to_followers: Dict[str, Optional[int]] = {}
    niche_map: Dict[str, str] = {}
    watchlist: List[Dict[str, Any]] = []
    matched_followers = 0

    for handle, url, slug, niche_name, name, created_at in profiles:
        key = handle.lower()
        handle_to_niche.setdefault(key, niche_name)
        niche_map[slug] = niche_name
        fol = (
            url_followers.get(_norm_url(url))
            or handle_followers.get(handle.lstrip("@").lower())
            or handle_followers.get(social_handle(url)[0].lstrip("@").lower())
        )
        med = handle_median.get(key)
        if not fol or not med:
            continue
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
    return watchlist, handle_to_niche, handle_to_followers, niche_map, matched_followers


def _score_post(
    *,
    week: str,
    date_str: str,
    handle: str,
    platform: str,
    niche: str,
    url: str,
    title: str,
    views: int,
    shares: int,
    followers: Optional[int],
    median_views: Optional[int],
) -> Dict[str, Any]:
    """Compute format, outlier ratio, V/F ratio, and ICP fit for a single post."""
    clean_title = " ".join((title or "").split())[:120]
    outlier_ratio = round(views / median_views, 2) if median_views else None
    views_per_follower = round(views / followers, 2) if followers else None
    return {
        "week": week,
        "date": date_str,
        "handle": handle,
        "platform": (platform or "other").capitalize(),
        "format": classify_format(clean_title, niche),
        "niche": niche,
        "url": url,
        "views": views,
        "shares": shares,
        "followers": followers,
        "median_views": median_views,
        "outlier_ratio": outlier_ratio,
        "views_per_follower": views_per_follower,
        "is_outlier": (outlier_ratio >= 3.0) if outlier_ratio is not None else None,
        "vf_gt_1": (views_per_follower > 1.0) if views_per_follower is not None else None,
        "icp_fit": score_icp_fit(clean_title, niche, followers, outlier_ratio),
        "title": clean_title,
    }


def _finalize_report(
    watchlist: List[Dict[str, Any]],
    posts: List[Dict[str, Any]],
    niches: List[Dict[str, str]],
    matched_followers: int,
) -> Dict[str, Any]:
    """Sort watchlist/posts and aggregate formats, weekly pairs, and summary stats."""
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

    format_counts: Dict[Tuple[str, str], int] = {}
    week_format_counts: Dict[Tuple[str, str], int] = {}
    outliers_3x = 0
    vf_gt_1_count = 0
    for p in posts:
        format_counts[(p["format"], p["niche"])] = format_counts.get((p["format"], p["niche"]), 0) + 1
        if p["week"]:
            wf = (p["week"], p["format"])
            week_format_counts[wf] = week_format_counts.get(wf, 0) + 1
        if p["is_outlier"]:
            outliers_3x += 1
        if p["vf_gt_1"]:
            vf_gt_1_count += 1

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


def build_outlier_report(
    profiles: Iterable[Tuple[str, str, str, str, str, str]],
    follower_rows: Iterable[Tuple[str, int]],
    cache_rows: Iterable[Tuple[str, str, str]],
    video_rows: Iterable[Tuple[str, str, str, str, Any, int, int]],
) -> Dict[str, Any]:
    """Compute creator baselines, post outlier scores, and niche supply/demand summary."""
    video_list = list(video_rows)
    url_followers, handle_followers = _index_followers(follower_rows)
    handle_median, handle_updated = _index_medians(cache_rows, video_list)
    watchlist, handle_to_niche, handle_to_followers, niche_map, matched_followers = _build_watchlist(
        profiles, url_followers, handle_followers, handle_median, handle_updated
    )

    posts: List[Dict[str, Any]] = []
    for plat, author, url, title, dt, views, shares in video_list:
        week, date_str = (f"{dt.isocalendar().year}-W{dt.isocalendar().week:02d}", dt.strftime("%Y-%m-%d")) if dt else ("", "")
        key = author.lower()
        fol = handle_to_followers.get(key)
        med = handle_median.get(key)
        if not views or int(views) <= 0 or not fol or not med:
            continue
        posts.append(
            _score_post(
                week=week,
                date_str=date_str,
                handle=author,
                platform=plat,
                niche=handle_to_niche.get(key, "Uncategorized"),
                url=url,
                title=title,
                views=int(views),
                shares=int(shares or 0),
                followers=fol,
                median_views=med,
            )
        )

    niches = [
        {"topic_slug": slug, "niche": name}
        for slug, name in sorted(niche_map.items(), key=lambda x: x[1].lower())
    ]
    return _finalize_report(watchlist, posts, niches, matched_followers)


def _search_topic_videos(
    topic: str,
    platforms: Sequence[str],
    cache_dir: Path,
    slug: str,
) -> List[Dict[str, Any]]:
    """Search a topic across platforms in parallel and deduplicate by URL."""
    from loop.errors import ErrorAggregator
    from loop.viral_analyzer.keyword_research import collect as kw_collect

    agg = ErrorAggregator(job_id=f"outlier-{slug}")
    raw_videos: List[Dict[str, Any]] = []
    seen_urls = set()

    def _search_one(plat: str) -> List[Dict[str, Any]]:
        try:
            items, _src = kw_collect.search_platform(
                platform=plat,
                query=topic,
                cache_dir=cache_dir,
                aggregator=agg,
                include_pages=True,
            )
            return items or []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(platforms)))) as pool:
        for items in pool.map(_search_one, platforms):
            for v in items:
                u = str(v.get("url") or v.get("reel_url") or "").strip()
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    raw_videos.append(v)
    return raw_videos


def _resolve_video_redirects(raw_videos: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve short/redirect video and author URLs in parallel and drop unresolved redirects."""
    redirect_urls = {
        u
        for v in raw_videos
        for u in (
            str(v.get("author_url") or "").strip(),
            str(v.get("url") or v.get("reel_url") or "").strip(),
        )
        if u and is_short_redirect_url(u)
    }
    resolved_map: Dict[str, str] = {}
    if redirect_urls:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for raw_u, res in zip(redirect_urls, pool.map(resolve_short_url, redirect_urls)):
                resolved_map[raw_u] = res

    cleaned: List[Dict[str, Any]] = []
    for v in raw_videos:
        v_copy = dict(v)
        raw_vurl = str(v_copy.get("url") or v_copy.get("reel_url") or "").strip()
        if raw_vurl in resolved_map:
            res_vurl = resolved_map[raw_vurl]
            if not res_vurl or is_short_redirect_url(res_vurl):
                continue
            v_copy["url"] = res_vurl
            v_copy["reel_url"] = res_vurl
            res_plat = detect_platform(res_vurl)
            if res_plat and res_plat != "web":
                v_copy["platform"] = res_plat

        raw_aurl = str(v_copy.get("author_url") or "").strip()
        if raw_aurl in resolved_map:
            res_raw = resolved_map[raw_aurl]
            if not res_raw or is_short_redirect_url(res_raw):
                v_copy["author_url"] = ""
                if str(v_copy.get("author_handle") or "").lower() == "goto":
                    v_copy["author_handle"] = ""
            else:
                res_handle, res_aurl = social_handle(res_raw)
                target_aurl = res_aurl or res_raw
                v_copy["author_url"] = target_aurl
                if not v_copy.get("author_handle") or str(v_copy.get("author_handle")).lower() == "goto":
                    v_copy["author_handle"] = res_handle
                res_plat = detect_platform(target_aurl)
                if res_plat and res_plat != "web":
                    v_copy["platform"] = res_plat
        elif is_short_redirect_url(raw_aurl):
            continue
        cleaned.append(v_copy)
    return cleaned


def _group_and_select_creators(
    raw_videos: Sequence[Dict[str, Any]],
    max_creators: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Group videos by creator, enrich follower counts, and prioritize <50k accounts."""
    from loop.viral_analyzer.keyword_research import collect as kw_collect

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
                "handle": c_handle or social_handle(c_url)[0],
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

    valid_creators = [c for c in creators if str(c.get("url") or "").startswith("http")]
    small_creators = sorted(
        [c for c in valid_creators if 0 < (parse_int(c.get("followers")) or 0) < 50_000],
        key=lambda c: -c["top_views"],
    )
    other_creators = sorted(
        [c for c in valid_creators if c not in small_creators],
        key=lambda c: -c["top_views"],
    )
    return valid_creators, (small_creators + other_creators)[:max_creators]


def _fetch_creator_reels_batch(
    selected: Sequence[Dict[str, Any]],
    cfg: Any,
    cache_dir: Path,
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch recent reels in parallel for selected creators."""
    from loop.viral_analyzer.profile_research import collect as prof_collect

    def _fetch_one(c: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
        target = {"handle": c["handle"], "url": c["url"], "platform": c["platform"], "name": c["name"]}
        try:
            return c["url"], prof_collect.fetch_target_reels(target, cfg, cache_dir=cache_dir) or []
        except Exception:
            return c["url"], []

    creator_reels: Dict[str, List[Dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for c_url, reels in pool.map(_fetch_one, selected):
            creator_reels[c_url] = reels
    return creator_reels


def _build_topic_watchlist(
    valid_creators: Sequence[Dict[str, Any]],
    creator_reels: Dict[str, List[Dict[str, Any]]],
    topic: str,
    slug: str,
    today_str: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Optional[int]], Dict[str, Optional[int]], int]:
    """Compute creator baseline median views and build watchlist entries for one topic."""
    watchlist: List[Dict[str, Any]] = []
    baseline_by_key: Dict[str, Optional[int]] = {}
    followers_by_key: Dict[str, Optional[int]] = {}
    matched_followers = 0

    for c in valid_creators:
        c_url = c["url"]
        handle = str(c["handle"] or social_handle(c_url)[0])
        fol = parse_int(c.get("followers"))
        fol = fol if (fol and fol > 0) else None
        reel_views = [
            int(v)
            for r in creator_reels.get(c_url, [])
            for v in [parse_int(r.get("view_count") or r.get("views"))]
            if v and v > 0
        ]
        all_views = reel_views or c["search_views"]
        med = round(statistics.median(all_views)) if all_views else None
        if not fol or not med:
            continue

        key = handle.lower()
        baseline_by_key[key] = med
        baseline_by_key[_norm_url(c_url)] = med
        followers_by_key[key] = fol
        followers_by_key[_norm_url(c_url)] = fol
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
    return watchlist, baseline_by_key, followers_by_key, matched_followers


def _score_topic_posts(
    raw_videos: Sequence[Dict[str, Any]],
    selected: Sequence[Dict[str, Any]],
    creator_reels: Dict[str, List[Dict[str, Any]]],
    topic: str,
    followers_by_key: Dict[str, Optional[int]],
    baseline_by_key: Dict[str, Optional[int]],
    cutoff: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Merge search videos and creator reels, deduplicate, filter by recency, and score outliers."""
    ref_now = now or datetime.now(timezone.utc)
    merged_items: List[Dict[str, Any]] = []
    merged_urls = set()

    for v in raw_videos:
        u = str(v.get("url") or v.get("reel_url") or "").strip()
        if u and u not in merged_urls and (parse_int(v.get("views")) or 0) > 0:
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

    posts: List[Dict[str, Any]] = []
    for item in merged_items:
        u = str(item.get("url") or item.get("reel_url") or "").strip()
        views_val = parse_int(item.get("views") or item.get("view_count")) or 0
        if not u or views_val <= 0:
            continue
        author = str(item.get("author_handle") or item.get("author_name") or social_handle(str(item.get("author_url") or ""))[0])
        a_url = _norm_url(str(item.get("author_url") or ""))
        fol = followers_by_key.get(a_url) or followers_by_key.get(author.lower()) or parse_int(item.get("author_followers"))
        fol = fol if (fol and fol > 0) else None
        med = baseline_by_key.get(a_url) or baseline_by_key.get(author.lower())
        if not fol or not med or not _within_max_age(item, cutoff, ref_now):
            continue
        shares_val = (parse_int(item.get("shares")) or 0) + (parse_int(item.get("saves")) or 0)
        week, date_str = _format_week_date(_parse_post_dt(item, ref_now))
        posts.append(
            _score_post(
                week=week,
                date_str=date_str,
                handle=author,
                platform=str(item.get("platform") or detect_platform(u)),
                niche=topic,
                url=u,
                title=str(item.get("title") or item.get("description") or ""),
                views=views_val,
                shares=shares_val,
                followers=fol,
                median_views=med,
            )
        )
    return posts


def run_topic_outlier_analysis(
    topics: Sequence[str],
    run_dir: Path,
    platforms: Sequence[str] = DEFAULT_PLATFORMS,
    max_creators_per_topic: int = 15,
    max_age_days: int = 30,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run live cross-platform search, follower enrichment, profile reel baselines, and outlier scoring."""
    from loop.viral_analyzer.glasser import ensure_glasser_env
    from loop.viral_analyzer.profile_research.config import ViralAnalyzerConfig

    ensure_glasser_env()
    run_dir = Path(run_dir).resolve()
    os.environ["VIRAL_APP_RUNS"] = str(run_dir)
    cache_dir = run_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cfg = ViralAnalyzerConfig()
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=max_age_days)) if max_age_days > 0 else None
    today_str = now.strftime("%Y-%m-%d")

    watchlist: List[Dict[str, Any]] = []
    posts: List[Dict[str, Any]] = []
    niches: List[Dict[str, str]] = []
    matched_followers = 0

    for topic in topics:
        slug = slugify(topic, default="topic")
        niches.append({"topic_slug": slug, "niche": topic})
        raw_videos = _resolve_video_redirects(_search_topic_videos(topic, platforms, cache_dir, slug))
        raw_videos = [v for v in raw_videos if _within_max_age(v, cutoff, now)]
        valid_creators, selected = _group_and_select_creators(raw_videos, max_creators_per_topic)
        creator_reels = _fetch_creator_reels_batch(selected, cfg, cache_dir)
        topic_wl, baseline_by_key, followers_by_key, topic_fol = _build_topic_watchlist(
            valid_creators, creator_reels, topic, slug, today_str
        )
        watchlist.extend(topic_wl)
        matched_followers += topic_fol
        posts.extend(
            _score_topic_posts(
                raw_videos,
                selected,
                creator_reels,
                topic,
                followers_by_key,
                baseline_by_key,
                cutoff=cutoff,
                now=now,
            )
        )

    report = _finalize_report(watchlist, posts, niches, matched_followers)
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
    assert is_short_redirect_url("https://www.google.com/goto?url=abc")
    assert social_handle("https://www.facebook.com/AutovisAi/videos/123/") == (
        "AutovisAi",
        "https://www.facebook.com/AutovisAi",
    )
    ref_now = datetime(2026, 12, 10, tzinfo=tz.utc)
    cutoff_30d = ref_now - timedelta(days=30)
    assert not _within_max_age({"url": "https://www.tiktok.com/@a/video/7461226507550297351"}, cutoff_30d, ref_now)
    assert _within_max_age({"url": "https://www.tiktok.com/@a/video/7706529352728595732"}, cutoff_30d, ref_now)
    assert not _within_max_age({"published_time": "1 year ago"}, cutoff_30d, ref_now)
    assert _within_max_age({"published_time": "2 weeks ago"}, cutoff_30d, ref_now)

    report = build_outlier_report(
        profiles=[
            ("alice", "https://www.instagram.com/alice/", "ai", "AI Tools", "Alice", "2026-12-01"),
            ("nofol", "https://www.instagram.com/nofol/", "ai", "AI Tools", "NoFol", "2026-12-01"),
        ],
        follower_rows=[("https://www.instagram.com/alice", 10000)],
        cache_rows=[
            ("alice", json.dumps([{"view_count": 2000}, {"view_count": 4000}]), "2026-12-07T00:00:00Z"),
            ("nofol", json.dumps([{"view_count": 1000}]), "2026-12-07T00:00:00Z"),
        ],
        video_rows=[
            ("instagram", "alice", "https://www.instagram.com/reel/1", "Review AI tool", datetime(2026, 12, 8, tzinfo=tz.utc), 50000, 120),
            ("instagram", "nofol", "https://www.instagram.com/reel/2", "Review AI tool", datetime(2026, 12, 8, tzinfo=tz.utc), 50000, 10),
        ],
    )
    assert report["stats"]["watchlist"] == 1 and report["stats"]["posts"] == 1
    assert report["stats"]["outliers_3x"] == 1 and report["stats"]["vf_gt_1"] == 1
    assert report["posts"][0]["format"] == "Review / Demo"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run outlier & supply/demand pipeline from live topics or aibrand DB")
    parser.add_argument("--topics", nargs="+", help="Topics to discover and analyze live")
    parser.add_argument("--platforms", default=",".join(DEFAULT_PLATFORMS), help="Comma-separated platforms")
    parser.add_argument("--run-dir", type=Path, default=Path("local/outlier-runs"), help="Cache/run directory")
    parser.add_argument("--max-creators-per-topic", type=int, default=15, help="Max creators to scrape per topic")
    parser.add_argument("--max-age-days", type=int, default=30, help="Only accept posts within N days (0 disables)")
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
            max_age_days=args.max_age_days,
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
