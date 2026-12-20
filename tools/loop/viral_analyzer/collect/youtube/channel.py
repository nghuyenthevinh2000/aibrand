"""YouTube channel URL parsing, HTML/Glasser metadata extraction, and multi-method collection."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from loop.viral_analyzer.collect import normalize

YOUTUBE_RESERVED_SEGMENTS = frozenset({
    "watch", "shorts", "playlist", "feed", "results", "hashtag", "live", "redirect",
})

_WORD_MULTIPLIERS: Dict[str, int] = {
    "thousand": 1_000,
    "nghìn": 1_000,
    "ngàn": 1_000,
    "million": 1_000_000,
    "triệu": 1_000_000,
    "billion": 1_000_000_000,
    "tỷ": 1_000_000_000,
}


def parse_follower_token(raw: str) -> int:
    text = (raw or "").strip().lower()
    if not text:
        return 0
    for word, mult in _WORD_MULTIPLIERS.items():
        if word in text:
            num_m = re.search(r"([0-9]+(?:[.,][0-9]+)*)", text)
            if num_m:
                try:
                    return int(round(float(num_m.group(1).replace(",", ".")) * mult))
                except ValueError:
                    pass
    return normalize.parse_compact_count(raw)


def parse_handle(url: str) -> Tuple[str, str]:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if parts and parts[0].startswith("@"):
        handle = parts[0].lstrip("@")
        return handle, f"https://www.youtube.com/@{handle}"
    if len(parts) >= 2 and parts[0] in {"channel", "c", "user"}:
        return parts[1], f"https://www.youtube.com/{parts[0]}/{parts[1]}"
    return (parts[0] if parts else parsed.netloc or "youtube"), url


def fetch_headers() -> Dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }


def build_reels_tab_url(author_url: str) -> str:
    base = (author_url or "").strip().rstrip("/")
    if not base:
        return ""
    return base if base.endswith("/shorts") else f"{base}/shorts"


def parse_followers_from_html(html: str) -> int:
    """Extract subscriber count from YouTube channel HTML."""
    if not html:
        return 0
    for pat in (
        r'"metadataParts":\[\{"text":\{"content":"([0-9]+(?:[.,][0-9]+)*\s*(?:thousand|million|billion|[KMB])?)\s+subscribers"',
        r'"accessibilityLabel":"([0-9]+(?:[.,][0-9]+)*\s*(?:thousand|million|billion|[KMB])?)\s+subscribers',
    ):
        m_yt = re.search(pat, html, re.IGNORECASE)
        if m_yt:
            count = parse_follower_token(m_yt.group(1))
            if count > 0:
                return count
    return 0


def parse_top_videos_from_html(
    html: str,
    existing_thumbs: set[str],
    need: int,
    *,
    thumb_dedupe_fn: Optional[Callable[[str], str]] = None,
    thumb_renderable_fn: Optional[Callable[[str], bool]] = None,
) -> List[Dict[str, Any]]:
    """Extract up to `need` YouTube video thumbnails/links from public channel HTML."""
    if need <= 0 or not html:
        return []
    dedupe_fn = thumb_dedupe_fn or (lambda u: u)
    renderable_fn = thumb_renderable_fn or (lambda u: bool(u))
    found: List[Dict[str, Any]] = []
    seen = {dedupe_fn(t) for t in existing_thumbs if renderable_fn(t)}
    for vid in re.findall(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', html):
        thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        key = dedupe_fn(thumb)
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "title": "",
            "url": f"https://www.youtube.com/watch?v={vid}",
            "thumbnail_url": thumb,
            "views": 0,
        })
        if len(found) >= need:
            return found
    return found


def extract_profile_meta(out: Dict[str, Any], handle: str = "") -> Dict[str, Any]:
    """Normalize a Glasser YouTube channel metadata payload."""
    raw_sub = (
        out.get("subscriberCountInt")
        or out.get("subscriberCount")
        or out.get("subscriberCountText")
        or out.get("subscribers")
    )
    followers = 0
    if raw_sub is not None and not isinstance(raw_sub, bool):
        if isinstance(raw_sub, (int, float)):
            followers = int(raw_sub) if raw_sub >= 0 else 0
        else:
            text = str(raw_sub).strip()
            if text:
                followers = normalize.parse_compact_count(text) or (int(text) if text.isdigit() else 0)
    return {
        "handle": handle or str(out.get("handle") or "").lstrip("@"),
        "name": out.get("name") or out.get("title") or handle,
        "followers": followers or 0,
    }


def fetch_via_glasser(
    url: str,
    *,
    handle: str = "",
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Fetch YouTube channel metadata & subscriber count via Glasser ScrapeCreators."""
    from loop.viral_analyzer.collect import enrichment

    return enrichment.fetch_profile_meta_glasser(
        url,
        "youtube",
        handle=handle,
        cache_dir=cache_dir,
        glasser_fn=glasser_fn,
    )


def fetch_via_html(
    url: str,
    *,
    timeout: float = 4.0,
) -> Dict[str, Any]:
    """Fetch YouTube channel subscriber count via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_public_html(url, "youtube", timeout=timeout)
    followers = enrichment.parse_followers_from_html("youtube", html) if html else 0
    return {"url": url, "platform": "youtube", "followers": followers}


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "html": fetch_via_html,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch YouTube channel collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
