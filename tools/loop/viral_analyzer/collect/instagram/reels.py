"""Instagram reels normalization, transcript, and Glasser collection."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize


def build_profile_query(handle: str, _profile_url: str, _config: Any) -> Tuple[str, str, int, Dict[str, Any]]:
    return "scrapecreators", "/v1/instagram/user/reels", 4, {"handle": handle.lstrip("@")}


def normalize_profile(
    data: Any,
    handle: str,
    fallback_url_fn: Optional[Callable[[str, str], str]] = None,
) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    items = data.get("items") or data.get("reels") or data.get("data") or []
    if not isinstance(items, list):
        return []
    out: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        v = normalize.unwrap_item(raw)
        code = str(v.get("code") or v.get("shortcode") or "")
        vid = str(v.get("pk") or v.get("id") or v.get("video_id") or code)
        url = str(v.get("url") or normalize._resolve_fallback("instagram", code, handle, fallback_url_fn))
        if not url and not vid:
            continue
        versions = v.get("video_versions") if isinstance(v.get("video_versions"), list) else []
        first_ver = versions[0] if versions and isinstance(versions[0], dict) else {}
        video_url = v.get("video_url") or first_ver.get("url")
        views = normalize.first_int(
            v.get("play_count"),
            v.get("ig_play_count"),
            v.get("view_count"),
            v.get("views"),
        ) or 0
        likes = normalize.first_int(v.get("like_count"), v.get("likes"))
        comments = normalize.first_int(v.get("comment_count"), v.get("comments"))
        cap = v.get("caption")
        desc = str(
            cap.get("text") if isinstance(cap, dict) else (cap or v.get("description") or v.get("title") or f"Reel by @{handle}")
        )
        item: Dict[str, Any] = {
            "video_id": vid,
            "url": url,
            "video_url": video_url,
            "view_count": views,
            "description": desc,
            "creation_time": v.get("creation_time") or v.get("created_at"),
            "timestamp": v.get("taken_at") or v.get("timestamp") or (cap.get("created_at") if isinstance(cap, dict) else None),
            "platform": "instagram",
        }
        if likes is not None:
            item["likes"] = likes
        if comments is not None:
            item["comments"] = comments
        out.append(item)
    return out


def extract_transcript(data: Dict[str, Any]) -> Optional[str]:
    trs = data.get("transcripts")
    if isinstance(trs, list):
        parts = [
            str(t.get("text") or "").strip()
            for t in trs
            if isinstance(t, dict) and isinstance(t.get("text"), str) and t.get("text").strip()
        ]
        return " ".join(parts) if parts else None
    tr = data.get("transcript")
    return tr.strip() if isinstance(tr, str) and tr.strip() else None


def fetch_via_glasser(
    target_or_url: Any,
    config: Any = None,
    **kwargs: Any,
) -> List[Dict[str, Any]]:
    """Fetch Instagram user reels via Glasser (with single-flight caching)."""
    from loop.viral_analyzer.collect import fetch_target_reels

    target = dict(target_or_url) if isinstance(target_or_url, dict) else {"url": str(target_or_url)}
    target["platform"] = "instagram"
    return fetch_target_reels(target, config, **kwargs)


def fetch_transcript_via_glasser(
    url: str,
    *,
    video_id: Optional[str] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch Instagram media transcript via Glasser ScrapeCreators."""
    from loop.viral_analyzer.video_research.transcriber.glasser import fetch_reel_transcript

    return fetch_reel_transcript(url, video_id=video_id, timeout=timeout, ctx=ctx)


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Instagram reels collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
