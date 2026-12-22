"""Creator discovery from collected contents + keyword (`creator_discovery` research brick)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from loop.viral_analyzer import profiling, runtime
from loop.viral_analyzer.collect import normalize
from loop.viral_analyzer.research.contracts import ContentItem
from loop.viral_analyzer.research.keyword import collect


def _to_content_dict(item: Any) -> Dict[str, Any]:
    """Normalize a raw reel/video dict or `ContentItem` into the dict shape expected by creator discovery."""
    if isinstance(item, ContentItem):
        raw = dict(item.raw) if isinstance(item.raw, dict) else {}
        return {
            **raw,
            "url": item.url,
            "reel_url": raw.get("reel_url") or item.url,
            "title": item.title,
            "platform": item.platform or raw.get("platform") or "web",
            "views": item.views,
            "author_handle": item.handle or raw.get("author_handle") or "",
            "author_name": raw.get("author_name") or item.handle,
            "author_url": raw.get("author_url") or (
                f"https://www.tiktok.com/@{item.handle.lstrip('@')}" if item.platform == "tiktok" and item.handle else ""
            ),
            "author_followers": item.followers if item.followers is not None else raw.get("author_followers"),
            "thumbnail_url": raw.get("thumbnail_url") or "",
        }
    return dict(item) if isinstance(item, dict) else {}


def discover_creators_from_contents(
    contents: Sequence[Any],
    keyword: str,
    *,
    run_dir: Optional[Path] = None,
    enrich_followers: bool = True,
    enrich_top_videos: bool = True,
    analyze_relevance: bool = True,
    min_relevance_score: int = 50,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    language: Optional[str] = None,
    timeout_sec: float = 240.0,
    ctx: Optional[runtime.EngineContext] = None,
    log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[List[Dict[str, Any]], int, List[Dict[str, Any]]], None]] = None,
    enrich_followers_fn: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> Dict[str, Any]:
    """Aggregate creators from contents, enrich followers/thumbnails, and filter by keyword relevance."""
    _log = log or (lambda _msg: None)
    cwd = Path(run_dir) if run_dir else Path("local/app-runs/creator_discovery")
    videos = [_to_content_dict(it) for it in (contents or [])]
    videos = [v for v in videos if v]
    videos.sort(key=lambda x: normalize.parse_int(x.get("views")), reverse=True)

    creators_map: Dict[str, Dict[str, Any]] = {}
    for v in videos:
        c_url = (v.get("author_url") or "").strip()
        c_handle = (v.get("author_handle") or v.get("author_name") or "").strip()
        c_key = c_url or (f"{v.get('platform')}:{c_handle}" if c_handle else "")
        if not c_key:
            continue
        top_vid_entry = {
            "title": str(v.get("title") or "")[:140],
            "url": str(v.get("url") or v.get("reel_url") or ""),
            "thumbnail_url": str(v.get("thumbnail_url") or ""),
            "views": normalize.parse_int(v.get("views")),
        }
        existing = creators_map.get(c_key)
        if not existing:
            creators_map[c_key] = {
                "name": v.get("author_name") or c_handle,
                "handle": c_handle,
                "url": c_url,
                "platform": v.get("platform") or "web",
                "followers": normalize.parse_int(v.get("author_followers")),
                "video_count": 1,
                "top_views": normalize.parse_int(v.get("views")),
                "top_videos": [top_vid_entry],
            }
        else:
            existing["video_count"] += 1
            existing["followers"] = max(existing["followers"], normalize.parse_int(v.get("author_followers")))
            existing["top_views"] = max(existing["top_views"], normalize.parse_int(v.get("views")))
            if len(existing["top_videos"]) < 3:
                existing["top_videos"].append(top_vid_entry)

    creators = sorted(creators_map.values(), key=lambda c: c["top_views"], reverse=True)
    if enrich_followers and creators:
        fn = enrich_followers_fn or collect._enrich_creator_followers
        with profiling.span("keyword", "enrich_followers"):
            fn(creators)

    if enrich_followers:
        creators = [
            c for c in creators
            if (c.get("url") or "").strip().startswith("http") and normalize.parse_int(c.get("followers")) > 0
        ]
    else:
        creators = [c for c in creators if (c.get("url") or c.get("handle"))]

    by_plat: Dict[str, List[Dict[str, Any]]] = {}
    for c in creators:
        by_plat.setdefault(str(c.get("platform") or "web"), []).append(c)
    buckets = list(by_plat.values())
    creators = [
        buckets[b_idx][i]
        for i in range(max((len(b) for b in buckets), default=0))
        for b_idx in range(len(buckets))
        if i < len(buckets[b_idx])
    ]
    total_creators = len(creators)

    followers_by_url = {c["url"]: c["followers"] for c in creators if c.get("url")}
    filtered_reels: List[Dict[str, Any]] = []
    for r in videos:
        r_url = (r.get("url") or r.get("reel_url") or "").strip()
        a_url = (r.get("author_url") or "").strip()
        if not r_url.startswith("http"):
            continue
        if enrich_followers:
            if a_url in followers_by_url:
                r["author_followers"] = followers_by_url[a_url]
                filtered_reels.append(r)
        else:
            if a_url in followers_by_url:
                r["author_followers"] = followers_by_url[a_url]
            filtered_reels.append(r)

    if on_progress is not None:
        try:
            on_progress([], total_creators, filtered_reels)
        except Exception:
            pass

    def _is_relevant_creator(c: Dict[str, Any]) -> bool:
        sc = c.get("relevance_score")
        return sc is not None and int(sc) > min_relevance_score

    filtered_out_count = 0
    if analyze_relevance and creators:
        analyzed_so_far: List[Dict[str, Any]] = []
        with profiling.span("keyword", "analyze_relevance"):
            for start in range(0, len(creators), 5):
                batch = creators[start : start + 5]
                if enrich_top_videos:
                    collect._enrich_creator_top_videos(batch)
                collect.analyze_creator_relevance(
                    keyword=keyword,
                    creators=batch,
                    reels=filtered_reels,
                    agent_id=agent_id,
                    model=model,
                    cwd=cwd,
                    log=_log,
                    ctx=ctx,
                    timeout_sec=timeout_sec,
                    language=language,
                    batch_size=5,
                )
                analyzed_so_far.extend(batch)
                if on_progress is not None:
                    ready_creators = [c for c in analyzed_so_far if _is_relevant_creator(c)]
                    ready_urls = {c["url"] for c in ready_creators if c.get("url")}
                    ready_reels = [r for r in filtered_reels if (r.get("author_url") or "").strip() in ready_urls]
                    try:
                        on_progress(ready_creators, total_creators, ready_reels)
                    except Exception:
                        pass

        off_topic_urls = {c["url"] for c in creators if c.get("url") and not _is_relevant_creator(c)}
        if off_topic_urls:
            filtered_out_count = len(off_topic_urls)
            creators = [c for c in creators if c.get("url") not in off_topic_urls]
            filtered_reels = [r for r in filtered_reels if (r.get("author_url") or "").strip() not in off_topic_urls]

    return {
        "keyword": keyword,
        "creators": creators,
        "reels": filtered_reels,
        "total_creators": len(creators),
        "filtered_out_count": filtered_out_count,
    }


__all__ = ["discover_creators_from_contents"]
