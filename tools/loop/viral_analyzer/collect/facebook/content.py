"""Facebook reels/video normalization, HTML engagement, transcript, and Glasser collection."""

from __future__ import annotations

import html as html_lib
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize
from loop.viral_analyzer.glasser import run_glasser_json

_ENGAGEMENT_PATTERNS: Dict[str, Tuple[re.Pattern[str], ...]] = {
    "likes": (
        re.compile(r'"unified_reactors"\s*:\s*\{\s*"count"\s*:\s*(\d+)'),
        re.compile(r'"likers"\s*:\s*\{\s*"count"\s*:\s*(\d+)'),
    ),
    "comments": (
        re.compile(r'"total_comment_count"\s*:\s*(\d+)'),
        re.compile(r'"comment_count"\s*:\s*\{\s*"total_count"\s*:\s*(\d+)'),
    ),
    "shares": (
        re.compile(r'"share_count_reduced"\s*:\s*"([^"]+)"'),
    ),
}


def canonicalize_url(match: re.Match[str], target_url: str) -> str:
    """Return canonical Facebook reel/post/permalink URL for a matched pattern."""
    clean = match.group(0).rstrip("/")
    if "/permalink.php" in clean.lower():
        qs = parse_qs(urlparse(target_url).query)
        story_fbid = (qs.get("story_fbid") or [match.group(1)])[0]
        page_id = (qs.get("id") or [""])[0]
        if page_id:
            return f"https://www.facebook.com/permalink.php?story_fbid={story_fbid}&id={page_id}"
        return f"https://www.facebook.com/permalink.php?story_fbid={story_fbid}"
    return clean


def build_profile_query(_handle: str, profile_url: str, config: Any) -> Tuple[str, str, int, Dict[str, Any]]:
    return (
        getattr(config, "glasser_provider", "scrapecreators"),
        getattr(config, "glasser_endpoint", "/v1/facebook/profile/reels"),
        getattr(config, "glasser_endpoint_version", 2),
        {"url": profile_url},
    )


def normalize_profile(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    del handle, fallback_url_fn
    if not isinstance(data, dict):
        return []
    reels = data.get("reels", [])
    return reels if isinstance(reels, list) else []


def extract_transcript(data: Dict[str, Any]) -> Optional[str]:
    tr = data.get("transcript")
    return tr.strip() if isinstance(tr, str) and tr.strip() else None


def parse_engagement_from_html(html: str) -> Dict[str, Any]:
    """Extract views, likes, comments, shares from Facebook item HTML or inline JSON."""
    out: Dict[str, Any] = {}
    if not html:
        return out
    for pat in _ENGAGEMENT_PATTERNS["likes"]:
        m = pat.search(html)
        if m:
            out["likes"] = int(m.group(1))
            break
    for pat in _ENGAGEMENT_PATTERNS["comments"]:
        m = pat.search(html)
        if m:
            out["comments"] = int(m.group(1))
            break
    for pat in _ENGAGEMENT_PATTERNS["shares"]:
        m = pat.search(html)
        if m:
            sv = normalize.parse_compact_count(m.group(1))
            if sv > 0:
                out["shares"] = sv
            break
    if not out:
        text = html_lib.unescape(html[:131_072])
        for field, pat in (
            ("views", r'([0-9]+(?:[.,][0-9]+)*\s*(?:TR|[KMBN])?)\s*(?:views|lượt xem)'),
            ("likes", r'([0-9]+(?:[.,][0-9]+)*\s*(?:TR|[KMBN])?)\s*(?:reactions|likes|cảm xúc|lượt thích)'),
            ("comments", r'([0-9]+(?:[.,][0-9]+)*\s*(?:TR|[KMBN])?)\s*(?:comments|bình luận)'),
            ("shares", r'([0-9]+(?:[.,][0-9]+)*\s*(?:TR|[KMBN])?)\s*(?:shares|lượt chia sẻ)'),
        ):
            m = re.search(pat, text, re.I)
            if m:
                v = normalize.parse_compact_count(m.group(1))
                if v > 0:
                    out[field] = v
    return out


def fetch_via_glasser(
    target_or_url: Any,
    config: Any = None,
    **kwargs: Any,
) -> List[Dict[str, Any]]:
    """Fetch a single page of Facebook profile reels via Glasser (with single-flight caching)."""
    from loop.viral_analyzer.collect import fetch_target_reels

    target = dict(target_or_url) if isinstance(target_or_url, dict) else {"url": str(target_or_url)}
    target["platform"] = "facebook"
    return fetch_target_reels(target, config, **kwargs)


def fetch_paginated_via_glasser(
    url: str,
    *,
    cache_dir: Optional[Path] = None,
    max_pages: int = 5,
) -> List[Dict[str, Any]]:
    """Paginate Facebook profile reels via ScrapeCreators."""
    all_reels: List[Dict[str, Any]] = []
    seen_ids = set()
    cursor: Optional[str] = None
    next_page_id: Optional[str] = None

    for _page in range(max(1, max_pages)):
        payload: Dict[str, Any] = {"url": url}
        if cursor:
            payload["cursor"] = cursor
        if next_page_id:
            payload["next_page_id"] = next_page_id
        data, _src, err = run_glasser_json(
            provider="scrapecreators",
            endpoint="/v1/facebook/profile/reels",
            version=4,
            payload=payload,
            cache_dir=cache_dir,
            sub_action="outlier_profile_reels",
            cache_sub_action="outlier_profile_reels_cache",
        )
        if err is not None or data is None:
            break
        from loop.viral_analyzer.collect.glasser_runner import unwrap_output

        out = unwrap_output(data)
        batch = out.get("reels") or out.get("data") or []
        added = 0
        for item in batch:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or item.get("video_id") or item.get("url") or "")
            if rid and rid in seen_ids:
                continue
            if rid:
                seen_ids.add(rid)
            all_reels.append(item)
            added += 1
        cursor = out.get("cursor")
        next_page_id = out.get("next_page_id")
        if not batch or added == 0 or not cursor:
            break

    return all_reels


def fetch_engagement_via_html(url: str, *, timeout: float = 5.0) -> Dict[str, Any]:
    """Fetch engagement counts for a single Facebook reel/video via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_item_public_html({"url": url, "platform": "facebook"}, timeout=timeout)
    return parse_engagement_from_html(html) if html else {}


def fetch_transcript_via_glasser(
    url: str,
    *,
    video_id: Optional[str] = None,
    cache_dir: Optional[Path] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch speech transcript for a Facebook video/reel via Glasser ScrapeCreators."""
    from loop.viral_analyzer.collect.glasser_runner import fetch_reel_transcript, unwrap_output

    if cache_dir is not None:
        data, _src, err = run_glasser_json(
            provider="scrapecreators",
            endpoint="/v1/facebook/post/transcript",
            version=4,
            payload={"url": url},
            cache_dir=cache_dir,
            timeout=timeout,
            sub_action="outlier_transcript",
            cache_sub_action="outlier_transcript_cache",
            ctx=ctx,
        )
        if err is not None or data is None:
            return ""
        out = unwrap_output(data)
        return str(out.get("transcript") or "").strip()

    return fetch_reel_transcript(url, video_id=video_id, timeout=timeout, ctx=ctx)
