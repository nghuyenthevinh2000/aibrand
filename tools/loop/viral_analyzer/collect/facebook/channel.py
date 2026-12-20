"""Facebook channel/profile URL parsing, metadata extraction, and multi-method collection."""

from __future__ import annotations

from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from loop.viral_analyzer.collect import cdp, normalize
from loop.viral_analyzer.collect.urls import resolve_short_url

FACEBOOK_RESERVED_SEGMENTS = frozenset({
    "share", "shares", "sharer", "sharer.php",
    "reel", "reels", "watch", "video", "videos",
    "groups", "events", "marketplace", "stories",
    "photo", "photos", "posts", "permalink.php",
    "login", "login.php", "help", "settings", "ads",
    "pages", "people", "pg", "hashtag", "search",
})

_FB_PROFILE_ID_RE = re.compile(r"profile\.php\?id=(\d+)", re.I)
_NUMERIC_FB_PROFILE_RE = re.compile(r"^https?://(?:www\.)?facebook\.com/(\d+)/?$", re.I)
_FB_FOLLOWERS_TEXT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?\s*(?:K|M|B|N|TR)?)\s*(?:followers|người theo dõi)",
    re.I,
)
_FB_REEL_HREF_RE = re.compile(r"/reel/(\d+)")


def parse_handle(url: str) -> Tuple[str, str]:
    """Return (handle, canonical_url) from a Facebook profile/reel/page URL."""
    lowered = url.lower()
    if "facebook.com/share/" in lowered or "fb.com/share/" in lowered:
        url = resolve_short_url(url)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    if "profile.php" in parsed.path and query.get("id"):
        profile_id = query["id"][0]
        return f"profile_{profile_id}", f"https://www.facebook.com/profile.php?id={profile_id}"
    parts = [part for part in parsed.path.split("/") if part]
    if parts:
        first_lower = parts[0].lower()
        if first_lower == "people" and len(parts) >= 3 and parts[2].isdigit():
            return f"profile_{parts[2]}", f"https://www.facebook.com/profile.php?id={parts[2]}"
        if first_lower == "pg" and len(parts) >= 2:
            return parts[1], f"https://www.facebook.com/{parts[1]}"
        if first_lower == "pages" and len(parts) >= 3 and parts[-1].isdigit():
            return f"profile_{parts[-1]}", f"https://www.facebook.com/profile.php?id={parts[-1]}"
        if first_lower in FACEBOOK_RESERVED_SEGMENTS:
            return first_lower, url
        handle = parts[0]
        return handle, f"https://www.facebook.com/{handle}"
    return parsed.netloc or "unknown", url


facebook_handle = parse_handle


def normalize_author_url(url: str) -> str:
    """Resolve canonical numeric Facebook profile URL when applicable."""
    cleaned = str(url or "").strip()
    if cleaned:
        m = _NUMERIC_FB_PROFILE_RE.match(cleaned)
        if m:
            return f"https://www.facebook.com/profile.php?id={m.group(1)}"
    return cleaned


def build_reels_tab_url(author_url: str) -> str:
    """Return the Reels tab URL for a Facebook profile/page URL."""
    cleaned = (author_url or "").strip()
    if not cleaned:
        return ""
    m = _FB_PROFILE_ID_RE.search(cleaned)
    if m:
        return f"https://www.facebook.com/profile.php?id={m.group(1)}&sk=reels_tab"
    return cleaned.rstrip("/") + "/reels/"


def parse_profile_reels_from_dom(
    header_text: str,
    links: Sequence[Dict[str, Any]],
) -> Tuple[Optional[int], Dict[str, int]]:
    """Parse (followers, {video_id: views}) from a Facebook Reels tab DOM snapshot."""
    followers: Optional[int] = None
    fm = _FB_FOLLOWERS_TEXT_RE.search(header_text or "")
    if fm:
        parsed_f = normalize.parse_compact_count(fm.group(1))
        if parsed_f > 0:
            followers = parsed_f

    views_by_vid: Dict[str, int] = {}
    for item in links or ():
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or "")
        rm = _FB_REEL_HREF_RE.search(href)
        if not rm:
            continue
        vid = rm.group(1)
        v = normalize.parse_compact_count(str(item.get("text") or "").strip())
        if v > 0:
            views_by_vid[vid] = max(views_by_vid.get(vid, 0), v)

    return followers, views_by_vid


def extract_profile_meta(out: Dict[str, Any], url: str = "", handle: str = "") -> Dict[str, Any]:
    """Normalize a Glasser Facebook profile metadata payload."""
    del handle
    return {
        "name": out.get("name") or "",
        "id": str(out.get("id") or ""),
        "url": out.get("url") or url,
        "category": out.get("category") or "",
        "followers": normalize.parse_int(out.get("followerCount") or out.get("followers")) or 0,
        "likes": normalize.parse_int(out.get("likeCount") or out.get("likes")) or 0,
        "talking_about": normalize.parse_int(out.get("talkingAboutCount")) or 0,
        "creation_date": out.get("creationDate") or "",
        "intro": out.get("pageIntro") or out.get("intro") or out.get("about") or "",
    }


def fetch_via_glasser(
    url: str,
    *,
    handle: str = "",
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Fetch Facebook page/profile metadata & followers via Glasser ScrapeCreators."""
    from loop.viral_analyzer.collect import enrichment

    return enrichment.fetch_profile_meta_glasser(
        url,
        "facebook",
        handle=handle,
        cache_dir=cache_dir,
        glasser_fn=glasser_fn,
    )


def fetch_via_html(
    url: str,
    *,
    timeout: float = 4.0,
) -> Dict[str, Any]:
    """Fetch Facebook page/profile follower count via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_public_html(url, "facebook", timeout=timeout)
    followers = enrichment.parse_followers_from_html("facebook", html) if html else 0
    return {"url": url, "platform": "facebook", "followers": followers}


def fetch_via_cdp(
    url: str,
    channel: Any,
    config: Any,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Open a Facebook profile's /reels/ tab via CDP to read followers and reel views."""
    js_extract = """(() => {
      const body = (document.body && document.body.innerText) || '';
      const links = Array.from(document.querySelectorAll('a[href*="/reel/"]')).map(a => ({
        href: a.getAttribute('href') || '',
        text: (a.innerText || '').trim()
      }));
      return {url: location.href, header: body.slice(0, 600), bodyText: body.slice(0, 1500), links};
    })()"""
    spawned_proc = None
    client = None
    try:
        if cdp_factory is not None:
            client = cdp_factory(channel.cdp_url or f"ws://127.0.0.1:{channel.cdp_port or 9222}/devtools/page/mock")
        else:
            ws_url, spawned_proc = cdp.ensure_browser(channel, config)
            client = cdp.CDPClient(ws_url, timeout=15.0)
        client.call("Page.enable")
        client.call("Runtime.enable")
        tab_url = build_reels_tab_url(url)
        client.call("Page.navigate", {"url": tab_url}, timeout=20.0)
        sleep_fn(2.5)
        res = client.call("Runtime.evaluate", {"expression": js_extract, "returnByValue": True}, timeout=10.0)
        val = (res.get("result") or {}).get("value") or {}
        challenge = cdp.detect_auth_or_challenge(str(val.get("url") or ""), str(val.get("bodyText") or ""))
        if challenge:
            return {"url": url, "platform": "facebook", "status": challenge, "followers": None, "views_by_vid": {}}
        followers, views_by_vid = parse_profile_reels_from_dom(
            str(val.get("header") or ""),
            val.get("links") or [],
        )
        return {
            "url": url,
            "platform": "facebook",
            "status": "ok",
            "followers": followers,
            "views_by_vid": views_by_vid,
        }
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if spawned_proc is not None:
            try:
                spawned_proc.terminate()
            except Exception:
                pass


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "html": fetch_via_html,
    "cdp": fetch_via_cdp,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Facebook channel collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
