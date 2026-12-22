"""Zero-input 7-day trending seed keyword discovery (SerpApi Google Trends + TikHub TikTok Trends)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.viral_analyzer import glasser, runtime
from loop.viral_analyzer.research.keyword_seed_7d.config import (
    CATEGORY_PRESETS,
    GOOGLE_CATEGORIES,
    TIKTOK_INDUSTRIES,
    resolve_category,
)

GOOGLE_PROVIDER = "serpapi"
GOOGLE_ENDPOINT = "/search?engine=google_trends_trending_now"
GOOGLE_VERSION = 1

TIKTOK_PROVIDER = "tikhub"
TIKTOK_ENDPOINT = "/api/v1/tiktok/ads/get_trends_hashtag_list"
TIKTOK_VERSION = 5


def _unwrap_output(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("output"), dict):
        return data["output"]
    return data if isinstance(data, dict) else {}


def _extract_list(obj: Any) -> List[Dict[str, Any]]:
    """Locate the first list of dicts inside TikHub's nested response envelope."""
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if not isinstance(obj, dict):
        return []
    for key in ("list", "hashtag_list", "items", "trending_searches"):
        val = obj.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    nested = obj.get("data")
    if nested is not None:
        return _extract_list(nested)
    return []


def fetch_google_seed_keywords(
    *,
    geo: str = "VN",
    hours: int = 168,
    category_id: Optional[int] = None,
    only_active: bool = True,
    hl: str = "vi",
    limit: int = 20,
    cache_dir: Optional[Path] = None,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
    """Fetch trending search keywords from SerpApi Google Trends Trending Now."""
    payload: Dict[str, Any] = {
        "geo": geo,
        "hours": hours,
        "only_active": only_active,
        "hl": hl,
    }
    if category_id is not None:
        payload["category_id"] = int(category_id)

    runner = glasser_fn or glasser.run_glasser_json
    data, source, err = runner(
        GOOGLE_PROVIDER,
        GOOGLE_ENDPOINT,
        GOOGLE_VERSION,
        payload,
        cache_dir,
        task_id=task_id,
        timeout=45.0,
        sub_action="keyword_seed_7d",
        cache_sub_action="keyword_seed_7d_cache",
        ctx=ctx,
    )
    if err is not None:
        return [], source, str(err)

    out = _unwrap_output(data)
    raw_items = out.get("trending_searches")
    if not isinstance(raw_items, list):
        return [], source, None

    items: List[Dict[str, Any]] = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        kw = str(row.get("query") or "").strip()
        if not kw:
            continue
        cats = row.get("categories")
        cat_names = [
            str(c.get("name")).strip()
            for c in cats
            if isinstance(c, dict) and c.get("name")
        ] if isinstance(cats, list) else []
        related = [
            str(r).strip()
            for r in (row.get("trend_breakdown") or [])
            if str(r).strip()
        ] if isinstance(row.get("trend_breakdown"), list) else []
        items.append({
            "keyword": kw,
            "source": "google",
            "search_volume": row.get("search_volume"),
            "increase_percentage": row.get("increase_percentage"),
            "active": row.get("active"),
            "categories": cat_names,
            "related": related,
        })
        if len(items) >= max(1, int(limit)):
            break
    return items, source, None


def fetch_tiktok_seed_keywords(
    *,
    country_code: str = "VN",
    time_range: int = 7,
    industry_id: Optional[int] = None,
    limit: int = 20,
    page: int = 1,
    cache_dir: Optional[Path] = None,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
    """Fetch trending hashtags from TikHub Creative Center hashtag list."""
    payload: Dict[str, Any] = {
        "country_code": country_code,
        "time_range": int(time_range),
        "limit": max(1, int(limit)),
        "page": max(1, int(page)),
    }
    if industry_id is not None:
        payload["industry_id"] = int(industry_id)

    runner = glasser_fn or glasser.run_glasser_json
    data, source, err = runner(
        TIKTOK_PROVIDER,
        TIKTOK_ENDPOINT,
        TIKTOK_VERSION,
        payload,
        cache_dir,
        task_id=task_id,
        timeout=45.0,
        sub_action="keyword_seed_7d",
        cache_sub_action="keyword_seed_7d_cache",
        ctx=ctx,
    )
    if err is not None:
        return [], source, str(err)

    raw_items = _extract_list(_unwrap_output(data))
    items: List[Dict[str, Any]] = []
    for row in raw_items:
        raw_name = (
            row.get("hashtagName")
            or row.get("hashtag_name")
            or row.get("name")
            or row.get("title")
            or row.get("keyword")
            or ""
        )
        kw = str(raw_name).strip().lstrip("#").strip()
        if not kw:
            continue
        items.append({
            "keyword": kw,
            "source": "tiktok",
            "rank": row.get("rankIndex") if row.get("rankIndex") is not None else row.get("rank"),
            "publish_cnt": row.get("publishCnt") if row.get("publishCnt") is not None else row.get("publish_cnt"),
            "video_views": row.get("vv") if row.get("vv") is not None else row.get("video_views"),
            "industry_ids": row.get("industryIDs") if row.get("industryIDs") is not None else row.get("industry_info"),
        })
        if len(items) >= max(1, int(limit)):
            break
    return items, source, None


def _interleave_unique(google_items: List[Dict[str, Any]], tiktok_items: List[Dict[str, Any]]) -> List[str]:
    """Interleave Google and TikTok keywords with case-insensitive deduplication."""
    out: List[str] = []
    seen: set[str] = set()
    max_len = max(len(google_items), len(tiktok_items), 0)
    for i in range(max_len):
        for bucket in (google_items, tiktok_items):
            if i >= len(bucket):
                continue
            kw = str(bucket[i].get("keyword") or "").strip()
            k = kw.lower()
            if kw and k not in seen:
                seen.add(k)
                out.append(kw)
    return out


def run_keyword_seed_7d(
    *,
    geo: str = "VN",
    hours: int = 168,
    time_range: int = 7,
    limit: int = 20,
    category: Optional[str] = None,
    category_id: Optional[int] = None,
    industry_id: Optional[int] = None,
    only_active: bool = True,
    hl: str = "vi",
    run_dir: Optional[Path] = None,
    save_run: bool = True,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Dict[str, Any]:
    """Fetch and merge trending seed keywords concurrently from Google Trends and TikTok Trends."""
    resolved_cat, resolved_ind = resolve_category(
        category=category,
        category_id=category_id,
        industry_id=industry_id,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        g_fut = pool.submit(
            fetch_google_seed_keywords,
            geo=geo,
            hours=hours,
            category_id=resolved_cat,
            only_active=only_active,
            hl=hl,
            limit=limit,
            task_id=task_id,
            glasser_fn=glasser_fn,
            ctx=ctx,
        )
        t_fut = pool.submit(
            fetch_tiktok_seed_keywords,
            country_code=geo,
            time_range=time_range,
            industry_id=resolved_ind,
            limit=limit,
            task_id=task_id,
            glasser_fn=glasser_fn,
            ctx=ctx,
        )
        g_items, _g_src, g_err = g_fut.result()
        t_items, _t_src, t_err = t_fut.result()

    errors: List[str] = []
    if g_err:
        errors.append(f"google: {g_err}")
    if t_err:
        errors.append(f"tiktok: {t_err}")

    keywords = _interleave_unique(g_items, t_items)
    now_dt = datetime.now(timezone.utc)
    run_id = f"{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{geo.lower()}"
    result = {
        "ok": bool(keywords),
        "run_id": run_id,
        "generated_at": now_dt.isoformat(),
        "geo": geo,
        "hours": hours,
        "time_range": time_range,
        "keywords": keywords,
        "by_platform": {
            "google": [x["keyword"] for x in g_items],
            "tiktok": [x["keyword"] for x in t_items],
        },
        "items": {
            "google": g_items,
            "tiktok": t_items,
        },
        "errors": errors,
    }
    if save_run:
        work_dir = Path(run_dir) if run_dir else Path("local/research_db/keyword_seed_7d")
        try:
            runtime.atomic_write_json(work_dir / "runs" / f"{run_id}.json", result)
            runtime.atomic_write_json(work_dir / "latest.json", result)
        except OSError:
            pass
    return result


__all__ = [
    "CATEGORY_PRESETS",
    "GOOGLE_CATEGORIES",
    "GOOGLE_ENDPOINT",
    "GOOGLE_PROVIDER",
    "GOOGLE_VERSION",
    "TIKTOK_ENDPOINT",
    "TIKTOK_INDUSTRIES",
    "TIKTOK_PROVIDER",
    "TIKTOK_VERSION",
    "fetch_google_seed_keywords",
    "fetch_tiktok_seed_keywords",
    "resolve_category",
    "run_keyword_seed_7d",
]
