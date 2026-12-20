"""Facebook post/reel comments collection and heat-ranking."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from loop.viral_analyzer.glasser import run_glasser_json
from loop.viral_analyzer.collect.normalize import parse_int


def _unwrap_output(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("output"), dict) and "provider" in data:
        return data["output"]
    return data if isinstance(data, dict) else {}


def normalize_comments(raw_comments: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalize, deduplicate, and heat-rank comments by `likes + 2 * replies`."""
    normalized: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str]] = set()

    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or item.get("body") or item.get("comment") or "").split())
        if not text:
            continue
        raw_author = item.get("author")
        if isinstance(raw_author, dict):
            author = str(raw_author.get("name") or raw_author.get("id") or "unknown")
        else:
            author = str(raw_author or "unknown")
        dedup_key = (author.lower(), text)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        likes = parse_int(item.get("reaction_count") or item.get("like_count") or item.get("likes")) or 0
        replies = parse_int(item.get("reply_count") or item.get("replies_count")) or 0
        heat_score = round(replies / max(likes, 1), 2)
        rank_score = likes + 2 * replies

        normalized.append({
            "author": author,
            "text": text,
            "likes": likes,
            "replies": replies,
            "heat_score": heat_score,
            "rank_score": rank_score,
            "created_at": item.get("created_at") or "",
        })

    normalized.sort(key=lambda c: (-c["rank_score"], -c["replies"], -c["likes"]))
    return normalized


def fetch_via_glasser(
    url: str,
    *,
    cache_dir: Optional[Path] = None,
    max_pages: int = 10,
    max_comments: int = 100,
) -> List[Dict[str, Any]]:
    """Paginate Facebook post/reel comments up to `max_comments` and return heat-ranked results."""
    raw_all: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    for _page in range(max(1, max_pages)):
        if len(raw_all) >= max_comments:
            break
        payload: Dict[str, Any] = {"url": url}
        if cursor:
            payload["cursor"] = cursor
        data, _src, err = run_glasser_json(
            provider="scrapecreators",
            endpoint="/v1/facebook/post/comments",
            version=4,
            payload=payload,
            cache_dir=cache_dir,
            sub_action="outlier_comments",
            cache_sub_action="outlier_comments_cache",
        )
        if err is not None or data is None:
            break
        out = _unwrap_output(data)
        batch = out.get("comments") or out.get("data") or []
        if not batch:
            break
        raw_all.extend(batch)
        cursor = out.get("cursor")
        if not cursor or len(raw_all) >= max_comments:
            break

    return normalize_comments(raw_all)[:max_comments]


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Facebook comments collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
