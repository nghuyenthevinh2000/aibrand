"""YouTube video/shorts normalization, transcript, HTML engagement, and Glasser collection."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
import urllib.request

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize


def build_profile_query(handle: str, profile_url: str, _config: Any) -> Tuple[str, str, int, Dict[str, Any]]:
    clean_h = handle.lstrip("@")
    is_shorts = "/shorts" in profile_url.lower()
    endpoint = "/v1/youtube/channel/shorts" if is_shorts else "/v1/youtube/channel-videos"
    payload: Dict[str, Any] = {
        "handle": clean_h,
        "sort": "newest" if is_shorts else "latest",
    }
    if "/channel/" in profile_url or (clean_h.startswith("UC") and len(clean_h) >= 20):
        payload["channelId"] = clean_h
    return "scrapecreators", endpoint, 4, payload


def normalize_profile(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    items = data.get("videos") or data.get("shorts") or data.get("reels") or []
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or v.get("videoId") or v.get("video_id") or "")
        url = str(v.get("url") or v.get("link") or normalize._resolve_fallback("youtube", vid, handle, fallback_url_fn))
        if not url and not vid:
            continue
        views = normalize.first_int(v.get("viewCountInt"), v.get("views"), v.get("viewCount"), v.get("view_count")) or 0
        likes = normalize.first_int(v.get("likeCountInt"), v.get("likes"), v.get("likeCount"))
        comments = normalize.first_int(v.get("commentCountInt"), v.get("comments"), v.get("commentCount"))
        item: Dict[str, Any] = {
            "video_id": vid,
            "url": url,
            "video_url": v.get("video_url"),
            "view_count": views,
            "description": str(v.get("title") or v.get("description") or f"Video by @{handle}"),
            "creation_time": v.get("creation_time") or v.get("publishDate") or v.get("publishedTime") or v.get("publishedTimeText"),
            "platform": "youtube",
        }
        if likes is not None:
            item["likes"] = likes
        if comments is not None:
            item["comments"] = comments
        out.append(item)
    return out


def extract_transcript(data: Dict[str, Any]) -> Optional[str]:
    txt = data.get("transcript_only_text")
    if isinstance(txt, str) and txt.strip():
        return txt.strip()
    tr = data.get("transcript")
    if isinstance(tr, list):
        parts = [
            str(seg.get("text") or "").strip()
            for seg in tr
            if isinstance(seg, dict) and str(seg.get("text") or "").strip()
        ]
        return " ".join(parts) if parts else None
    return tr.strip() if isinstance(tr, str) and tr.strip() else None


def parse_engagement_from_html(html: str) -> Dict[str, Any]:
    """Extract views, likes, comments, and publishDate from YouTube video HTML."""
    out: Dict[str, Any] = {}
    if not html:
        return out
    mv = re.search(r'"viewCount"\s*:\s*"(\d+)"', html)
    if mv:
        out["views"] = int(mv.group(1))
    for pat in (
        r'like this video along with ([0-9,]+) other',
        r'"likeCount"\s*:\s*(\d+)',
    ):
        ml = re.search(pat, html, re.I)
        if ml:
            out["likes"] = int(ml.group(1).replace(",", ""))
            break
    for pat in (
        r'"commentCount"\s*:\s*\{\s*"simpleText"\s*:\s*"([^"]+)"',
        r'"commentCount"\s*:\s*(\d+)',
    ):
        mc = re.search(pat, html)
        if mc:
            cv = normalize.parse_compact_count(mc.group(1))
            if cv > 0 or mc.group(1).strip() == "0":
                out["comments"] = cv
            break
    mp = re.search(r'"publishDate"\s*:\s*"([^"]+)"', html)
    if mp:
        out["published_at"] = mp.group(1)
    return out


def fetch_via_glasser(
    target_or_url: Any,
    config: Any = None,
    **kwargs: Any,
) -> List[Dict[str, Any]]:
    """Fetch YouTube channel videos/shorts via Glasser (with single-flight caching)."""
    from loop.viral_analyzer.collect import fetch_target_reels

    target = dict(target_or_url) if isinstance(target_or_url, dict) else {"url": str(target_or_url)}
    target["platform"] = "youtube"
    return fetch_target_reels(target, config, **kwargs)


def fetch_via_html(url: str, *, timeout: float = 5.0) -> Dict[str, Any]:
    """Fetch single YouTube video engagement & publishDate via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_item_public_html({"url": url, "platform": "youtube"}, timeout=timeout)
    return parse_engagement_from_html(html) if html else {}


def fetch_transcript_via_glasser(
    url: str,
    *,
    video_id: Optional[str] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch YouTube video transcript via Glasser ScrapeCreators."""
    from loop.viral_analyzer.video_research.transcriber.glasser import fetch_reel_transcript

    return fetch_reel_transcript(url, video_id=video_id, timeout=timeout, ctx=ctx)


def fetch_oembed_author(url: str, *, timeout: float = 3.0) -> Optional[tuple[str, str]]:
    """Resolve YouTube video author (handle, canonical_url) via public oEmbed."""
    from loop.viral_analyzer.collect import platforms

    try:
        oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe=':/?=&')}&format=json"
        with urllib.request.urlopen(oembed_url, timeout=timeout) as resp:
            au = str(json.loads(resp.read().decode("utf-8")).get("author_url") or "")
            if au:
                return platforms.social_handle(au)
    except Exception:
        pass
    return None


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "html": fetch_via_html,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch YouTube video collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
