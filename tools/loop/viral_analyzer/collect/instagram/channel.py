"""Instagram channel/profile URL parsing, metadata extraction, and multi-method collection."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from loop.viral_analyzer.collect import normalize
from loop.viral_analyzer.collect.urls import is_short_redirect_url, resolve_short_url

INSTAGRAM_RESERVED_SEGMENTS = frozenset({
    "reel", "reels", "p", "tv", "stories", "share", "explore", "accounts",
})


def parse_handle(url: str) -> Tuple[str, str]:
    if is_short_redirect_url(url):
        url = resolve_short_url(url)
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if parts and parts[0].lower() not in INSTAGRAM_RESERVED_SEGMENTS:
        handle = parts[0].lstrip("@")
        return handle, f"https://www.instagram.com/{handle}/"
    return (parts[0] if parts else parsed.netloc or "instagram"), url


def extract_profile_meta(out: Dict[str, Any], handle: str = "") -> Dict[str, Any]:
    """Normalize a Glasser Instagram profile metadata payload."""
    return {
        "handle": handle or str(out.get("uniqueId") or out.get("username") or ""),
        "name": out.get("nickname") or out.get("full_name") or out.get("name") or handle,
        "followers": normalize.parse_int(
            out.get("followerCount") or out.get("follower_count") or out.get("followers")
        ) or 0,
    }


def fetch_via_glasser(
    url: str,
    *,
    handle: str = "",
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Fetch Instagram profile metadata & follower count via Glasser ScrapeCreators."""
    from loop.viral_analyzer.collect import enrichment

    return enrichment.fetch_profile_meta_glasser(
        url,
        "instagram",
        handle=handle,
        cache_dir=cache_dir,
        glasser_fn=glasser_fn,
    )


def fetch_via_html(
    url: str,
    *,
    timeout: float = 4.0,
) -> Dict[str, Any]:
    """Fetch Instagram profile follower count via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_public_html(url, "instagram", timeout=timeout)
    followers = enrichment.parse_followers_from_html("instagram", html) if html else 0
    return {"url": url, "platform": "instagram", "followers": followers}


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "html": fetch_via_html,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Instagram channel collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
