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

DEFAULT_RESEARCH_DB_DIR = Path("local/research_db/outlier_research")
DEFAULT_CREATORS_DB = DEFAULT_RESEARCH_DB_DIR / "creators.json"
DEFAULT_OUT_PATH = DEFAULT_RESEARCH_DB_DIR / "latest.json"
DEFAULT_ENV_PATH = Path(__file__).resolve().parents[4] / "local" / "deployment-service" / ".env"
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
    if isinstance(raw_ts, dict):
        raw_ts = raw_ts.get("timestamp") or raw_ts.get("sec") or raw_ts.get("value")
    if raw_ts is not None and raw_ts != "":
        if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool):
            epoch = float(raw_ts) / 1000.0 if float(raw_ts) > 1e11 else float(raw_ts)
            try:
                return datetime.fromtimestamp(epoch, tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                pass
        raw_str = str(raw_ts).strip()
        if raw_str.isdigit():
            epoch = float(raw_str) / 1000.0 if len(raw_str) >= 12 else float(raw_str)
            try:
                return datetime.fromtimestamp(epoch, tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                pass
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


def load_creators_db(
    db_path: Path,
    content_lines: Optional[Sequence[str]] = None,
    page_id: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """Load saved creators grouped by content line from a JSON DB file."""
    raw = json.loads(Path(db_path).read_text(encoding="utf-8"))
    raw_lines = raw.get("content_lines") or {}
    if not isinstance(raw_lines, dict):
        raise ValueError(f"Invalid creators DB (missing content_lines dict): {db_path}")

    wanted = {
        tok.strip().lower()
        for item in (content_lines or [])
        for tok in str(item).split(",")
        if tok.strip()
    }
    target_page = (page_id or "").strip().lower()
    selected: Dict[str, Dict[str, Any]] = {}
    for line_key, line_cfg in raw_lines.items():
        if wanted and line_key.lower() not in wanted:
            continue
        if not isinstance(line_cfg, dict):
            continue
        if target_page and str(line_cfg.get("page_id") or "").strip().lower() != target_page:
            continue
        creators = [
            c for c in (line_cfg.get("creators") or [])
            if isinstance(c, dict) and c.get("active", True) is not False and str(c.get("url") or "").startswith("http")
        ]
        if creators:
            selected[line_key] = {**line_cfg, "creators": creators}
    return selected


def run_creators_outlier_analysis(
    db_path: Path = DEFAULT_CREATORS_DB,
    content_lines: Optional[Sequence[str]] = None,
    page_id: Optional[str] = None,
    run_dir: Path = DEFAULT_RESEARCH_DB_DIR,
    max_age_days: int = 30,
    out_path: Optional[Path] = DEFAULT_OUT_PATH,
) -> Dict[str, Any]:
    """Track saved creators from `creators.json`, grouped by content line, and score outliers."""
    from loop.viral_analyzer.glasser import ensure_glasser_env
    from loop.viral_analyzer.keyword_research import collect as kw_collect
    from loop.viral_analyzer.outlier_research import collect as out_collect
    from loop.viral_analyzer.profile_research.config import ViralAnalyzerConfig

    ensure_glasser_env()
    lines = load_creators_db(db_path, content_lines=content_lines, page_id=page_id)
    if not lines:
        raise ValueError(f"No active creators matched in {db_path} (content_lines={content_lines}, page_id={page_id})")

    run_dir = Path(run_dir).resolve()
    os.environ["VIRAL_APP_RUNS"] = str(run_dir)
    cache_dir = run_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cfg = ViralAnalyzerConfig()
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=max_age_days)) if max_age_days > 0 else None
    today_str = now.strftime("%Y-%m-%d")
    run_stamp = now.strftime("%Y%m%dT%H%M%SZ")

    watchlist: List[Dict[str, Any]] = []
    posts: List[Dict[str, Any]] = []
    niches: List[Dict[str, str]] = []
    matched_followers = 0

    for line_key, line_cfg in lines.items():
        slug = slugify(line_key, default="line")
        line_label = str(line_cfg.get("label") or line_key)
        line_page_id = str(line_cfg.get("page_id") or "")
        line_strategy = str(line_cfg.get("strategy") or line_key)
        niches.append({"topic_slug": slug, "niche": line_label, "page_id": line_page_id, "strategy": line_strategy})

        creators: List[Dict[str, Any]] = []
        for c in line_cfg["creators"]:
            c_url = str(c["url"]).strip()
            plat = str(c.get("platform") or detect_platform(c_url)).lower()
            handle = str(c.get("handle") or social_handle(c_url)[0]).strip()
            creators.append({
                "name": str(c.get("name") or handle),
                "handle": handle,
                "url": c_url,
                "platform": plat,
                "followers": parse_int(c.get("followers")) or 0,
                "top_views": 0,
                "video_count": 0,
                "search_views": [],
            })

        try:
            from loop.viral_analyzer import enrichment

            enrichment.enrich_creators(
                creators,
                stages=("cache", "html", "glasser"),
                cache_dir=cache_dir,
            )
        except Exception:
            pass

        creator_reels = _fetch_creator_reels_batch(creators, cfg, cache_dir)
        line_wl, baseline_by_key, followers_by_key, line_fol = _build_topic_watchlist(
            creators, creator_reels, line_label, slug, today_str
        )
        for item in line_wl:
            item["content_line"] = line_key
            item["page_id"] = line_page_id
            item["strategy"] = line_strategy
        watchlist.extend(line_wl)
        matched_followers += line_fol
        line_posts = _score_topic_posts(
            [],
            creators,
            creator_reels,
            line_label,
            followers_by_key,
            baseline_by_key,
            cutoff=cutoff,
            now=now,
        )
        for p in line_posts:
            p["content_line"] = line_key
            p["page_id"] = line_page_id
            p["strategy"] = line_strategy
        posts.extend(line_posts)

    report = _finalize_report(watchlist, posts, niches, matched_followers)
    report["generated_at"] = now.isoformat()
    report["creators_db"] = str(db_path)
    report["content_lines"] = list(lines.keys())
    atomic_write_json(run_dir / "runs" / run_stamp / "report.json", report)
    if out_path is not None:
        atomic_write_json(out_path, report)
    return report


def run_profile_outlier_analysis(
    profile_url: str,
    run_dir: Path,
    enrich_top: int = 2,
    comment_pages: int = 10,
    max_comments: int = 100,
    trend_keywords: Optional[Sequence[str]] = None,
    geo: str = "VN",
    timeframe: str = "3m",
    language: str = "vi",
    score_intensity: bool = True,
    auto_trends: bool = True,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Analyze a single profile's reels for outliers, comment intensity (0-3), and comment-driven Google Trends."""
    from loop.viral_analyzer.glasser import ensure_glasser_env
    from loop.viral_analyzer.outlier_research import collect
    from loop.viral_analyzer.outlier_research.prompt import build_outlier_insight_prompt

    ensure_glasser_env()
    run_dir = Path(run_dir).resolve()
    cache_dir = run_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    from loop.viral_analyzer import enrichment

    with ThreadPoolExecutor(max_workers=2) as pool:
        prof_fut = pool.submit(enrichment.fetch_profile_meta_glasser, profile_url, "facebook", cache_dir=cache_dir)
        reels_fut = pool.submit(collect.fetch_facebook_reels, profile_url, cache_dir)
        profile = prof_fut.result()
        reels = reels_fut.result()

    view_vals = [
        int(v)
        for r in reels
        for v in [parse_int(r.get("view_count") or r.get("views"))]
        if v and v > 0
    ]
    baseline_median = round(statistics.median(view_vals)) if view_vals else None
    followers = parse_int(profile.get("followers")) or None
    handle = str(profile.get("name") or social_handle(profile_url)[0])
    platform = detect_platform(profile_url) or "facebook"
    niche = str(profile.get("category") or "General")

    posts: List[Dict[str, Any]] = []
    for r in reels:
        u = str(r.get("url") or r.get("reel_url") or "").strip()
        views_val = parse_int(r.get("view_count") or r.get("views")) or 0
        if not u or views_val <= 0:
            continue
        desc = str(r.get("description") or r.get("title") or "").strip()
        week, date_str = _format_week_date(_parse_post_dt(r))
        scored = _score_post(
            week=week,
            date_str=date_str,
            handle=handle,
            platform=platform,
            niche=niche,
            url=u,
            title=desc,
            views=views_val,
            shares=(parse_int(r.get("shares")) or 0) + (parse_int(r.get("saves")) or 0),
            followers=followers,
            median_views=baseline_median,
        )
        scored["description"] = desc
        scored["duration_sec"] = round((parse_int(r.get("play_time_in_ms")) or 0) / 1000.0, 1)
        posts.append(scored)

    posts.sort(
        key=lambda p: (
            -(p["outlier_ratio"] if p["outlier_ratio"] is not None else -1.0),
            -p["views"],
        )
    )

    # Prefer >=3x outliers, then fall back to top-viewed posts up to enrich_top.
    outliers = [p for p in posts if p.get("is_outlier")]
    non_outliers = [p for p in posts if not p.get("is_outlier")]
    to_enrich = (outliers + non_outliers)[: max(0, enrich_top)]

    if to_enrich:
        def _enrich_one(post: Dict[str, Any]) -> Tuple[str, str, List[Dict[str, Any]]]:
            with ThreadPoolExecutor(max_workers=2) as inner:
                t_fut = inner.submit(collect.fetch_facebook_transcript, post["url"], cache_dir)
                c_fut = inner.submit(collect.fetch_facebook_comments, post["url"], cache_dir, comment_pages, max_comments)
                return post["url"], t_fut.result(), c_fut.result()

        with ThreadPoolExecutor(max_workers=min(4, len(to_enrich))) as pool:
            enriched_map = {url: (tr, cm) for url, tr, cm in pool.map(_enrich_one, to_enrich)}

        all_enriched_comments: List[Dict[str, Any]] = []
        subjects: List[str] = []
        seen_subjects: set[str] = set()
        total_rising_queries = 0
        total_autocomplete = 0

        for post in to_enrich:
            transcript, comments = enriched_map.get(post["url"], ("", []))
            all_enriched_comments.extend(comments)

            if score_intensity and comments:
                scored_comments, intensity_summary, emotion_matrix = collect.score_comment_intensity(
                    comments,
                    post_context={"title": post.get("title", ""), "transcript": transcript[:400]},
                )
            else:
                scored_comments = comments
                intensity_summary, emotion_matrix = collect.aggregate_intensity([])

            high_intensity = sorted(
                scored_comments,
                key=lambda c: (-float(c.get("emotional_intensity") or 0.0), -int(c.get("rank_score") or 0)),
            )[:15]
            top_comments = sorted(
                scored_comments,
                key=lambda c: (-int(c.get("rank_score") or 0), -float(c.get("emotional_intensity") or 0.0)),
            )[:30]

            subject = (str(trend_keywords[0]).strip() if trend_keywords else "") or collect.extract_main_subject(
                [post.get("title", ""), transcript]
            )
            rising_trends: Dict[str, List[Dict[str, Any]]] = {"rising_topics": [], "rising_queries": [], "top_queries": []}
            autocomplete: List[str] = []
            if auto_trends and subject:
                with ThreadPoolExecutor(max_workers=2) as tpool:
                    rt_fut = tpool.submit(
                        collect.fetch_rising_trends,
                        subject,
                        cache_dir,
                        language_code=language,
                    )
                    ac_fut = tpool.submit(
                        collect.fetch_google_autocomplete,
                        subject,
                        cache_dir,
                        gl=geo.lower(),
                        hl=language,
                    )
                    rising_trends = rt_fut.result()
                    autocomplete = ac_fut.result()

            if subject and subject.lower() not in seen_subjects:
                seen_subjects.add(subject.lower())
                subjects.append(subject)
            total_rising_queries += len(rising_trends.get("rising_queries") or [])
            total_autocomplete += len(autocomplete)

            post["transcript"] = transcript
            post["comments_summary"] = {
                "total_fetched": len(comments),
                "total_scored": intensity_summary.get("total_scored", 0),
                "high_debate_count": sum(1 for c in comments if c["replies"] >= 3 and c["heat_score"] >= 0.3),
                "max_likes": max((c["likes"] for c in comments), default=0),
                "max_replies": max((c["replies"] for c in comments), default=0),
            }
            post["intensity_summary"] = intensity_summary
            post["emotion_matrix"] = emotion_matrix
            post["main_subject"] = subject
            post["rising_trends"] = rising_trends
            post["autocomplete_suggestions"] = autocomplete
            post["high_intensity_comments"] = high_intensity
            post["top_comments"] = top_comments
    else:
        all_enriched_comments = []
        subjects = []
        total_rising_queries = 0
        total_autocomplete = 0

    report = {
        "profile": {**profile, "baseline_median_views": baseline_median},
        "stats": {
            "posts": len(posts),
            "outliers_3x": sum(1 for p in posts if p.get("is_outlier")),
            "vf_gt_1": sum(1 for p in posts if p.get("vf_gt_1")),
            "enriched": len(to_enrich),
            "comments_fetched": len(all_enriched_comments),
            "subjects": len(subjects),
            "rising_queries": total_rising_queries,
            "autocomplete": total_autocomplete,
        },
        "subjects": subjects,
        "posts": posts,
    }
    report["agent_prompt"] = build_outlier_insight_prompt(report, language=language)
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

    from loop.viral_analyzer.outlier_research import collect as _collect

    norm_c = _collect.normalize_comments([
        {"author": {"name": "A"}, "text": "  Low likes high reply  ", "reaction_count": 10, "reply_count": 20},
        {"author": {"name": "B"}, "text": "High likes", "reaction_count": 30, "reply_count": 0},
        {"author": {"name": "A"}, "text": "Low likes high reply", "reaction_count": 10, "reply_count": 20},
        {"author": {"name": "C"}, "text": "   ", "reaction_count": 99, "reply_count": 99},
    ])
    assert len(norm_c) == 2
    assert norm_c[0]["author"] == "A" and norm_c[0]["heat_score"] == 2.0 and norm_c[0]["rank_score"] == 50
    assert norm_c[1]["author"] == "B" and norm_c[1]["heat_score"] == 0.0

    assert _collect.summarize_trend_series("rising_kw", [{"value": 10}, {"value": 10}, {"value": 10}, {"value": 10}, {"value": 80}])["trend_status"] == "rising"
    assert _collect.summarize_trend_series("peaked_kw", [{"value": 90}, {"value": 80}, {"value": 40}, {"value": 20}, {"value": 10}])["trend_status"] == "peaked"
    assert _collect.summarize_trend_series("flat_kw", [{"value": 0}, {"value": 0}, {"value": 0}])["trend_status"] == "flat"

    import tempfile

    with tempfile.TemporaryDirectory() as tmpd:
        tmp_db = Path(tmpd) / "creators.json"
        tmp_db.write_text(json.dumps({
            "schema_version": 1,
            "content_lines": {
                "ai": {"page_id": "ai_page_2", "label": "AI", "creators": [{"handle": "a1", "url": "https://www.facebook.com/a1", "active": True}]},
                "off": {"page_id": "ai_page_1", "label": "Off", "creators": [{"handle": "a2", "url": "https://www.facebook.com/a2", "active": False}]},
            },
        }), encoding="utf-8")
        loaded = load_creators_db(tmp_db, content_lines=["ai"])
        assert list(loaded.keys()) == ["ai"] and len(loaded["ai"]["creators"]) == 1
        assert list(load_creators_db(tmp_db, page_id="ai_page_2").keys()) == ["ai"]
        assert load_creators_db(tmp_db, content_lines=["off"]) == {}

    from loop.viral_analyzer.outlier_research import prompt as _prompt

    summary, matrix = _collect.aggregate_intensity([
        {"text": "Nổ quá", "likes": 10, "replies": 20, "heat_score": 2.0, "rank_score": 50, "emotional_intensity": 2.8, "emotion": "Anger / Mockery"},
        {"text": "Thánh nổ", "likes": 5, "replies": 5, "heat_score": 1.0, "rank_score": 15, "emotional_intensity": 2.1, "emotion": "Anger / Mockery"},
        {"text": "Hay quá", "likes": 30, "replies": 2, "heat_score": 0.07, "rank_score": 34, "emotional_intensity": 1.1, "emotion": "Admiration / Pride"},
    ])
    assert summary["total_scored"] == 3 and summary["avg_intensity"] == 2.0
    assert summary["top_emotion"] == "Anger / Mockery" and summary["top_emotion_freq_pct"] == 66.7
    assert matrix[0]["frequency_count"] == 2 and matrix[0]["power_score"] > matrix[1]["power_score"]

    assert _collect._extract_proper_phrases("TS. Phạm Hy Hiếu chia sẻ") == ["Phạm Hy Hiếu"]
    assert _collect.extract_main_subject(["TS. Phạm Hy Hiếu chia sẻ"], api_key="") == "Phạm Hy Hiếu"

    parsed_rt = _collect.parse_rising_trends({
        "tasks": [{"result": [{"items": [
            {"type": "google_trends_topics_list", "data": {"rising": [{"topic_title": "Elon Musk", "topic_type": "Person", "value": 305100}]}},
            {"type": "google_trends_queries_list", "data": {"rising": [{"query": "tiến sĩ hiếu", "value": 1211750}], "top": [{"query": "tiến sĩ hiếu", "value": 100}]}},
        ]}]}]
    })
    assert parsed_rt["rising_topics"][0]["title"] == "Elon Musk" and parsed_rt["rising_topics"][0]["growth_pct"] == 305100
    assert parsed_rt["rising_queries"][0]["query"] == "tiến sĩ hiếu" and parsed_rt["rising_queries"][0]["growth_pct"] == 1211750

    parsed_ac = _collect.parse_autocomplete({"output": {"data": {"suggestions": [{"value": "phạm hy hiếu phốt"}]}}})
    assert parsed_ac == ["phạm hy hiếu phốt"]

    sample_report = {
        "profile": {"name": "Test Page", "followers": 1000, "baseline_median_views": 500, "creation_date": "2026-12-07"},
        "subjects": ["Phạm Hy Hiếu"],
        "posts": [{
            "url": "https://fb.com/reel/1",
            "views": 50000,
            "outlier_ratio": 100.0,
            "duration_sec": 25.0,
            "transcript": "Hello",
            "intensity_summary": summary,
            "emotion_matrix": matrix,
            "main_subject": "Phạm Hy Hiếu",
            "rising_trends": parsed_rt,
            "autocomplete_suggestions": parsed_ac,
            "high_intensity_comments": [],
        }],
    }
    vi_prompt = _prompt.build_outlier_insight_prompt(sample_report, language="vi")
    en_prompt = _prompt.build_outlier_insight_prompt(sample_report, language="en")
    assert "Test Page" in vi_prompt and "Anger / Mockery" in vi_prompt and "tiến sĩ hiếu" in vi_prompt
    assert "Test Page" in en_prompt and "Next-Video Brief" in en_prompt


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run outlier & supply/demand pipeline from profile, live topics, or aibrand DB")
    parser.add_argument("--profile", default="", help="Single creator profile URL to analyze for outliers + comments")
    parser.add_argument("--enrich-top", type=int, default=2, help="Enrich top N posts with transcript + comments")
    parser.add_argument("--comment-pages", type=int, default=10, help="Max comment pages per enriched post")
    parser.add_argument("--max-comments", type=int, default=100, help="Max comments to fetch per enriched post")
    parser.add_argument("--trends", nargs="+", help="Optional keywords (up to 5) to check on Google Trends")
    parser.add_argument("--geo", default="VN", help="Google Trends country/region code (default: VN)")
    parser.add_argument("--timeframe", default="3m", help="Google Trends timeframe (default: 3m)")
    parser.add_argument("--lang", default="vi", help="Prompt language: vi or en (default: vi)")
    parser.add_argument("--no-intensity", action="store_true", help="Skip Gemini Decisions comment intensity scoring")
    parser.add_argument("--no-auto-trends", action="store_true", help="Skip extracting Google Trends keywords from comments")
    parser.add_argument("--print-prompt", action="store_true", help="Print the generated agent_prompt to stdout")
    parser.add_argument("--topics", nargs="+", help="Topics to discover and analyze live")
    parser.add_argument("--creators-db", type=Path, default=DEFAULT_CREATORS_DB, help="Saved creators JSON DB path")
    parser.add_argument("--content-line", nargs="+", help="Content line(s) from creators.json (e.g. ai)")
    parser.add_argument("--page", default="", help="Filter creators.json by page_id (e.g. ai_page_1 or ai_page_2)")
    parser.add_argument("--platforms", default=",".join(DEFAULT_PLATFORMS), help="Comma-separated platforms")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RESEARCH_DB_DIR, help="Cache/run directory")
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

    if args.profile:
        report = run_profile_outlier_analysis(
            profile_url=args.profile,
            run_dir=args.run_dir,
            enrich_top=args.enrich_top,
            comment_pages=args.comment_pages,
            max_comments=args.max_comments,
            trend_keywords=args.trends,
            geo=args.geo,
            timeframe=args.timeframe,
            language=args.lang,
            score_intensity=not args.no_intensity,
            auto_trends=not args.no_auto_trends,
            out_path=args.out,
        )
        if args.print_prompt:
            print(report.get("agent_prompt", ""))
        else:
            print(json.dumps({
                "out": str(args.out),
                "profile_name": report["profile"].get("name", ""),
                **report["stats"],
            }, ensure_ascii=False))
        return 0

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

    if args.content_line or args.page or (not args.dsn and not os.environ.get("DATABASE_URL") and args.creators_db.is_file()):
        report = run_creators_outlier_analysis(
            db_path=args.creators_db,
            content_lines=args.content_line,
            page_id=args.page or None,
            run_dir=args.run_dir,
            max_age_days=args.max_age_days,
            out_path=args.out,
        )
        print(json.dumps({"out": str(args.out), "content_lines": report.get("content_lines", []), **report["stats"]}))
        return 0

    dsn = args.dsn or os.environ.get("DATABASE_URL", "")
    if not dsn:
        parser.error("Provide --content-line / --creators-db, --topics, or --dsn / DATABASE_URL")

    report = run_outlier_pipeline(dsn, args.out)
    print(json.dumps({"out": str(args.out), **report["stats"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
