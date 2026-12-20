"""Centralized, single-purpose & multi-stage platform enrichment utilities.

Platform-specific HTML/DOM/Glasser parsers live in ``collect/{facebook,youtube,tiktok,instagram}/``.
This module coordinates transport fetching, caching, and multi-stage assemblers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import urllib.request

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import normalize, platforms


def _unwrap_glasser_output(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("output"), dict) and "provider" in data:
        return data["output"]
    return data if isinstance(data, dict) else {}


def _extract_count(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    parsed = normalize.parse_compact_count(text)
    if parsed > 0:
        return parsed
    if text.isdigit():
        return int(text)
    return None


# -- Layer 1: Pure Extractors (delegating per platform) ----------------------

def parse_followers_from_html(platform: str, html: str) -> int:
    """Extract follower/subscriber count from raw HTML or rendered page text."""
    if not html:
        return 0
    if (platform or "").strip().lower() == "youtube":
        from loop.viral_analyzer.collect.youtube import channel as yt_ch

        count = yt_ch.parse_followers_from_html(html)
        if count > 0:
            return count
    m_json = re.search(r'"followerCount"\s*:\s*(\d+)', html)
    if m_json:
        return int(m_json.group(1))
    m = re.search(
        r'([0-9]+(?:[.,][0-9]+)*\s*(?:thousand|million|billion|nghìn|ngàn|triệu|tỷ|TR|[KMBN])?)\s+(?:subscribers|Followers|followers|người theo dõi|lượt thích|members|thành viên)',
        html,
        re.IGNORECASE,
    )
    if not m:
        return 0
    from loop.viral_analyzer.collect.youtube.channel import parse_follower_token

    return parse_follower_token(m.group(1))


def parse_engagement_from_html(platform: str, html: str) -> Dict[str, Any]:
    """Extract views, likes, comments, shares, and published_at from item HTML or inline JSON."""
    if not html:
        return {}
    plat = (platform or "").strip().lower()
    if plat == "youtube":
        from loop.viral_analyzer.collect.youtube.video import parse_engagement_from_html as _parse

        return _parse(html)
    if plat == "tiktok":
        from loop.viral_analyzer.collect.tiktok.video import parse_engagement_from_html as _parse

        return _parse(html)
    from loop.viral_analyzer.collect.facebook.reels import parse_engagement_from_html as _parse

    return _parse(html)


def build_profile_reels_tab_url(platform: str, author_url: str) -> str:
    """Return the Reels/Shorts tab URL for a creator profile URL."""
    cleaned = (author_url or "").strip()
    if not cleaned:
        return ""
    plat = (platform or platforms.detect_platform(cleaned)).strip().lower()
    if plat == "youtube":
        from loop.viral_analyzer.collect.youtube.channel import build_reels_tab_url

        return build_reels_tab_url(cleaned)
    if plat == "facebook":
        from loop.viral_analyzer.collect.facebook.channel import build_reels_tab_url

        return build_reels_tab_url(cleaned)
    return cleaned


def parse_profile_reels_from_dom(
    platform: str,
    header_text: str,
    links: Sequence[Dict[str, Any]],
) -> Tuple[Optional[int], Dict[str, int]]:
    """Parse (followers, {video_id: views}) from a profile Reels tab DOM snapshot."""
    del platform
    from loop.viral_analyzer.collect.facebook.channel import parse_profile_reels_from_dom as _parse

    return _parse(header_text, links)


def parse_top_videos_from_html(
    platform: str,
    html: str,
    url: str,
    existing_thumbs: set[str],
    need: int,
    *,
    thumb_dedupe_fn: Optional[Callable[[str], str]] = None,
    thumb_renderable_fn: Optional[Callable[[str], bool]] = None,
    inline_thumb_fn: Optional[Callable[[str], str]] = None,
) -> List[Dict[str, Any]]:
    """Extract up to `need` video thumbnails/links from public channel HTML."""
    if need <= 0 or not html:
        return []
    dedupe_fn = thumb_dedupe_fn or (lambda u: u)
    renderable_fn = thumb_renderable_fn or (lambda u: bool(u))
    inline_fn = inline_thumb_fn or (lambda u: u)
    if (platform or "").strip().lower() == "youtube" or "youtube.com" in url:
        from loop.viral_analyzer.collect.youtube.channel import parse_top_videos_from_html as _parse

        return _parse(html, existing_thumbs, need, thumb_dedupe_fn=dedupe_fn, thumb_renderable_fn=renderable_fn)

    found: List[Dict[str, Any]] = []
    seen = {dedupe_fn(t) for t in existing_thumbs if renderable_fn(t)}
    patterns = (
        r'"(?:cover|originCover|dynamicCover|thumbnail_url|display_url)"\s*:\s*"(https?:[^"]+)"',
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https?://[^"\']+)["\']',
    )
    for pat in patterns:
        for raw_u in re.findall(pat, html):
            thumb = raw_u.replace("\\u002F", "/").replace("\\u0026", "&").replace("\\/", "/").strip()
            key = dedupe_fn(thumb)
            if not thumb.startswith(("http://", "https://")) or key in seen:
                continue
            thumb = inline_fn(thumb)
            if not thumb or not renderable_fn(thumb):
                continue
            seen.add(key)
            found.append({"title": "", "url": url, "thumbnail_url": thumb, "views": 0})
            if len(found) >= need:
                return found
    return found


def extract_profile_meta(
    platform: str,
    data: Any,
    url: str = "",
    handle: str = "",
) -> Dict[str, Any]:
    """Normalize a Glasser profile metadata payload into a uniform dict."""
    out = _unwrap_glasser_output(data)
    plat = (platform or "facebook").strip().lower()
    if plat == "youtube":
        from loop.viral_analyzer.collect.youtube.channel import extract_profile_meta as _extract

        return _extract(out, handle=handle)
    if plat == "facebook":
        from loop.viral_analyzer.collect.facebook.channel import extract_profile_meta as _extract

        return _extract(out, url=url, handle=handle)
    if plat == "tiktok":
        from loop.viral_analyzer.collect.tiktok.channel import extract_profile_meta as _extract

        return _extract(out, handle=handle)
    from loop.viral_analyzer.collect.instagram.channel import extract_profile_meta as _extract

    return _extract(out, handle=handle)


def extract_item_metrics(platform: str, data: Any) -> List[Dict[str, Any]]:
    """Normalize Glasser profile-reels / channel-videos response into metric dicts."""
    out = _unwrap_glasser_output(data)
    spec = platforms.get_platform(platform)
    if spec is not None and spec.normalize_profile_fn is not None and platform != "facebook":
        raw_items = spec.normalize_profile_fn(out, "")
    else:
        raw_items = out.get("reels") or out.get("videos") or out.get("aweme_list") or out.get("items") or out.get("data") or []
    if not isinstance(raw_items, list):
        return []
    items: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        views = 0
        for rk in ("view_count", "play_count", "views", "video_view_count"):
            pv = _extract_count(item.get(rk))
            if pv is not None and pv > 0:
                views = pv
                break
        music = item.get("music") if isinstance(item.get("music"), dict) else {}
        items.append({
            "video_id": str(item.get("id") or item.get("video_id") or "").strip(),
            "url": str(item.get("url") or item.get("reel_url") or "").strip(),
            "views": views,
            "likes": normalize.parse_int(item.get("likes") or item.get("like_count") or item.get("reaction_count")),
            "comments": normalize.parse_int(item.get("comments") or item.get("comment_count")),
            "shares": normalize.parse_int(item.get("shares") or item.get("share_count")),
            "creation_time": item.get("creation_time") or item.get("published_time") or "",
            "audio_title": str(music.get("title") or item.get("audio_title") or "").strip(),
        })
    return items


# -- Layer 2: Pluggable Transport Fetchers -----------------------------------

def channel_fetch_headers(url: str, platform: str = "") -> Dict[str, str]:
    """Return appropriate User-Agent / Accept-Language headers for public channel HTML."""
    if (platform or "").lower() == "youtube" or "youtube.com" in (url or ""):
        from loop.viral_analyzer.collect.youtube.channel import fetch_headers

        return fetch_headers()
    if "tiktok.com" in (url or ""):
        from loop.viral_analyzer.collect.tiktok.channel import fetch_headers

        return fetch_headers()
    return {
        "User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "Accept-Language": "en-US,en;q=0.9",
    }


def fetch_public_html(
    url: str,
    platform: str = "",
    *,
    timeout: float = 4.0,
    need_full: bool = False,
) -> str:
    """Fetch public profile/channel HTML ($0) with platform-appropriate headers."""
    if not url or not url.startswith("http"):
        return ""
    is_yt = (platform or "").lower() == "youtube" or "youtube.com" in url
    target_url = url.rstrip("/")
    if is_yt and need_full and not target_url.endswith(("/videos", "/shorts")):
        target_url = f"{target_url}/videos"
    headers = channel_fetch_headers(url, platform)
    read_limit = 262_144 if (is_yt or need_full) else 32_768
    for attempt in range(2):
        try:
            req = urllib.request.Request(target_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read() if is_yt else resp.read(read_limit)
            return raw.decode("utf-8", errors="ignore")
        except Exception:
            if attempt == 0:
                time.sleep(0.3)
    return ""


def fetch_item_public_html(item: Dict[str, Any], *, timeout: float = 5.0) -> str:
    """Fetch public HTML for a single video/reel URL ($0)."""
    url = str(item.get("url") or item.get("reel_url") or "").strip()
    if not url or not url.startswith("http"):
        return ""
    plat = str(item.get("platform") or platforms.detect_platform(url)).strip().lower()
    if plat == "facebook":
        headers = {"User-Agent": "facebookexternalhit/1.1", "Accept-Language": "en-US,en;q=0.9"}
        read_limit = 262_144
    else:
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        }
        read_limit = None if plat == "youtube" else 524_288
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read() if read_limit is None else resp.read(read_limit)
        return raw.decode("utf-8", errors="ignore")
    except Exception:
        return ""


def fetch_profile_meta_glasser(
    url: str,
    platform: str = "",
    *,
    handle: str = "",
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Fetch profile metadata via Glasser ScrapeCreators."""
    from loop.viral_analyzer import glasser

    plat = (platform or platforms.detect_platform(url)).strip().lower()
    clean_h = (handle or platforms.social_handle(url)[0]).strip().lstrip("@")
    if plat == "facebook":
        endpoint, version, payload, sub = "/v1/facebook/profile", 4, {"url": url}, "enrich_fb_profile"
    elif plat == "youtube":
        endpoint, version, payload, sub = "/v1/youtube/channel", 6, {"handle": f"@{clean_h}"}, "enrich_yt_channel"
    elif plat == "tiktok":
        endpoint, version, payload, sub = "/v1/tiktok/profile", 4, {"handle": clean_h}, "enrich_tt_profile"
    elif plat == "instagram":
        endpoint, version, payload, sub = "/v1/instagram/profile", 4, {"handle": clean_h}, "enrich_ig_profile"
    else:
        return {"url": url, "followers": 0, "error": f"unsupported platform {plat}"}

    run_json = glasser_fn or glasser.run_glasser_json
    if run_json is glasser.run_glasser_json:
        data, _src, err = run_json(
            provider="scrapecreators",
            endpoint=endpoint,
            version=version,
            payload=payload,
            cache_dir=cache_dir,
            sub_action=sub,
            cache_sub_action=f"{sub}_cache",
        )
    else:
        data, _src, err = run_json("scrapecreators", endpoint, version, payload, cache_dir)
    if err is not None or data is None:
        return {"url": url, "handle": clean_h, "followers": 0, "error": str(err) if err else "no data"}
    return extract_profile_meta(plat, data, url=url, handle=clean_h)


def fetch_item_metrics_glasser(
    author_url: str,
    platform: str = "facebook",
    *,
    cache_dir: Optional[Path] = None,
    max_pages: int = 2,
    glasser_fn: Optional[Callable[..., Any]] = None,
) -> List[Dict[str, Any]]:
    """Fetch recent item metrics (views/likes/comments) from a creator profile via Glasser."""
    from loop.viral_analyzer import glasser

    plat = (platform or platforms.detect_platform(author_url) or "facebook").strip().lower()
    run_json = glasser_fn or glasser.run_glasser_json

    def _call(provider: str, endpoint: str, version: int, payload: Dict[str, Any], sub: str):
        if run_json is glasser.run_glasser_json:
            return run_json(
                provider=provider,
                endpoint=endpoint,
                version=version,
                payload=payload,
                cache_dir=cache_dir,
                sub_action=sub,
                cache_sub_action=f"{sub}_cache",
            )
        return run_json(provider, endpoint, version, payload, cache_dir)

    if plat == "facebook":
        all_items: List[Dict[str, Any]] = []
        seen_ids = set()
        cursor: Optional[str] = None
        next_page_id: Optional[str] = None
        for _ in range(max(1, max_pages)):
            payload: Dict[str, Any] = {"url": author_url}
            if cursor:
                payload["cursor"] = cursor
            if next_page_id:
                payload["next_page_id"] = next_page_id
            data, _src, err = _call("scrapecreators", "/v1/facebook/profile/reels", 4, payload, "enrich_fb_reels")
            if err is not None or data is None:
                break
            out = _unwrap_glasser_output(data)
            batch = extract_item_metrics("facebook", out)
            added = 0
            for it in batch:
                rid = it["video_id"] or it["url"]
                if rid and rid in seen_ids:
                    continue
                if rid:
                    seen_ids.add(rid)
                all_items.append(it)
                added += 1
            cursor = out.get("cursor")
            next_page_id = out.get("next_page_id")
            if not batch or added == 0 or not cursor:
                break
        return all_items

    spec = platforms.get_platform(plat)
    if spec is None or spec.profile_query_fn is None:
        return []
    handle = platforms.social_handle(author_url)[0]
    provider, endpoint, version, payload = spec.profile_query_fn(handle, author_url, None)
    data, _src, err = _call(provider, endpoint, version, payload, f"enrich_{plat}_reels")
    if err is not None or data is None:
        return []
    return extract_item_metrics(plat, data)


# -- Layer 3: Single-Purpose Stage Functions ---------------------------------

def normalize_author_url(url: str, platform: str = "", handle: str = "") -> str:
    """Resolve canonical author URL (including numeric Facebook profile.php?id=...)."""
    author_url = str(url or "").strip()
    plat = (platform or (platforms.detect_platform(author_url) if author_url else "facebook")).strip().lower()
    if not author_url and handle:
        author_url = platforms.default_profile_url(plat, str(handle))
    if plat == "facebook" and author_url:
        from loop.viral_analyzer.collect.facebook.channel import normalize_author_url as _norm_fb

        return _norm_fb(author_url)
    return author_url


def _resolve_target_url(target: Dict[str, Any], url_key: str) -> str:
    raw = str(target.get(url_key) or "").strip()
    plat = str(target.get("platform") or "").strip().lower()
    handle = str(target.get("author_handle") or target.get("handle") or "").strip()
    return normalize_author_url(raw, plat, handle)


def stage_cache_followers(
    targets: List[Dict[str, Any]],
    *,
    url_key: str = "url",
    follower_key: str = "followers",
) -> List[Dict[str, Any]]:
    """Stage 0 ($0): Fill missing followers from centralized DB/JSON cache."""
    from loop.viral_analyzer import cache

    missing = [t for t in targets if not (normalize.parse_int(t.get(follower_key)) > 0) and _resolve_target_url(t, url_key)]
    if not missing:
        return []
    urls = list(dict.fromkeys(_resolve_target_url(t, url_key) for t in missing))
    cached_map = cache.read_cached_followers(urls)
    still_missing: List[Dict[str, Any]] = []
    for t in missing:
        u = _resolve_target_url(t, url_key)
        hit = cached_map.get(u)
        if hit and hit > 0:
            t[follower_key] = int(hit)
        else:
            still_missing.append(t)
    return still_missing


def stage_html_followers(
    targets: List[Dict[str, Any]],
    *,
    url_key: str = "url",
    follower_key: str = "followers",
    html_fetcher: Optional[Callable[[str, str], str]] = None,
    write_cache: bool = True,
    max_workers: int = 6,
) -> List[Dict[str, Any]]:
    """Stage 1 ($0): Fetch HTML (public HTTP or CDP) and parse follower counts."""
    from loop.viral_analyzer import cache

    missing = [t for t in targets if not (normalize.parse_int(t.get(follower_key)) > 0) and _resolve_target_url(t, url_key)]
    if not missing:
        return []

    fetcher = html_fetcher or (lambda u, p: fetch_public_html(u, p))
    unique_pairs: Dict[str, str] = {}
    for t in missing:
        u = _resolve_target_url(t, url_key)
        if u and u not in unique_pairs:
            unique_pairs[u] = str(t.get("platform") or platforms.detect_platform(u))

    def _fetch_one(pair: Tuple[str, str]) -> Tuple[str, int]:
        u, p = pair
        try:
            html = fetcher(u, p)
            return u, parse_followers_from_html(p, html)
        except Exception:
            return u, 0

    resolved: Dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(unique_pairs)))) as pool:
        for u, cnt in pool.map(_fetch_one, unique_pairs.items()):
            if cnt > 0:
                resolved[u] = cnt

    if write_cache and resolved:
        cache.write_cached_followers(list(resolved.items()))

    still_missing: List[Dict[str, Any]] = []
    for t in missing:
        u = _resolve_target_url(t, url_key)
        if u in resolved:
            t[follower_key] = resolved[u]
        else:
            still_missing.append(t)
    return still_missing


def stage_html_engagement(
    items: List[Dict[str, Any]],
    *,
    html_fetcher: Optional[Callable[[Dict[str, Any]], str]] = None,
    max_workers: int = 6,
) -> int:
    """Stage 1b ($0): Extract views/likes/comments/shares/published_at from item HTML."""
    targets = [
        it for it in items
        if isinstance(it, dict)
        and it.get("url")
        and (
            int(it.get("views") or 0) == 0
            or int(it.get("likes") or 0) == 0
            or (str(it.get("platform") or "").lower() == "youtube" and not it.get("published_at"))
        )
    ]
    if not targets:
        return 0

    def _apply(it: Dict[str, Any], html_str: str) -> bool:
        parsed = parse_engagement_from_html(str(it.get("platform") or ""), html_str)
        if not parsed:
            return False
        changed = False
        for k in ("views", "likes", "comments", "shares"):
            if k in parsed and isinstance(parsed[k], int):
                prev = int(it.get(k) or 0)
                if parsed[k] > prev:
                    it[k] = parsed[k]
                    changed = True
        if parsed.get("published_at") and not it.get("published_at"):
            it["published_at"] = parsed["published_at"]
            if "timestamp_unknown" in it:
                it["timestamp_unknown"] = False
            changed = True
        return changed

    updated = 0
    if html_fetcher is not None:
        for it in targets:
            try:
                if _apply(it, html_fetcher(it)):
                    updated += 1
            except Exception:
                continue
        return updated

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(targets)))) as pool:
        html_list = list(pool.map(fetch_item_public_html, targets))
    for it, html_str in zip(targets, html_list):
        if html_str and _apply(it, html_str):
            updated += 1
    return updated


def stage_dom_profile_reels(
    items: List[Dict[str, Any]],
    *,
    dom_fetcher: Callable[[str, str, set[str]], Tuple[str, Sequence[Dict[str, Any]]]],
    cache_dir: Optional[Path] = None,
) -> Dict[str, int]:
    """Stage 1c ($0): Extract author_followers + video views from profile Reels tab DOM."""
    author_jobs: Dict[str, Tuple[str, List[Dict[str, Any]], set[str]]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        plat = str(it.get("platform") or "facebook").lower()
        views = normalize.parse_int(it.get("views") or it.get("play_count") or it.get("view_count"))
        if it.get("author_followers") is not None and views > 0:
            continue
        aurl = _resolve_target_url(it, "author_url")
        if not aurl:
            continue
        if aurl not in author_jobs:
            author_jobs[aurl] = (plat, [], set())
        author_jobs[aurl][1].append(it)
        vid = str(it.get("video_id") or "").strip()
        if vid:
            author_jobs[aurl][2].add(vid)

    resolved_followers: Dict[str, int] = {}
    for aurl, (plat, reels_list, vids) in author_jobs.items():
        foll: Optional[int] = None
        vmap: Dict[str, int] = {}
        cache_file: Optional[Path] = None
        if cache_dir is not None:
            digest = hashlib.sha256(aurl.encode("utf-8")).hexdigest()[:20]
            cache_file = Path(cache_dir) / f"cdp_{digest}.json"
            if cache_file.exists():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    foll = cached.get("followers")
                    vmap = {str(k): int(v) for k, v in (cached.get("views_by_vid") or {}).items()}
                except Exception:
                    foll, vmap = None, {}

        if foll is None and not vmap:
            tab_url = build_profile_reels_tab_url(plat, aurl)
            header_text, links = dom_fetcher(aurl, tab_url, vids)
            foll, vmap = parse_profile_reels_from_dom(plat, header_text, links)
            if cache_file is not None and (foll is not None or vmap):
                runtime.atomic_write_json(
                    cache_file,
                    {"author_url": aurl, "followers": foll, "views_by_vid": vmap},
                )

        if isinstance(foll, int) and foll > 0:
            resolved_followers[aurl] = foll
        for r in reels_list:
            if r.get("author_followers") is None and isinstance(foll, int) and foll > 0:
                r["author_followers"] = foll
            vid = str(r.get("video_id") or "")
            if normalize.parse_int(r.get("views")) == 0 and vid in vmap:
                r["views"] = int(vmap[vid])

    return resolved_followers


def stage_glasser_followers(
    targets: List[Dict[str, Any]],
    *,
    url_key: str = "url",
    follower_key: str = "followers",
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    profile_meta_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    write_cache: bool = True,
    max_workers: int = 8,
) -> Dict[str, int]:
    """Stage 2 (paid): Fetch missing followers via Glasser profile endpoints."""
    from loop.viral_analyzer import cache

    missing = [t for t in targets if not (normalize.parse_int(t.get(follower_key)) > 0) and _resolve_target_url(t, url_key)]
    if not missing:
        return {}

    unique_urls: Dict[str, Tuple[str, str]] = {}
    for t in missing:
        u = _resolve_target_url(t, url_key)
        if u and u not in unique_urls:
            plat = str(t.get("platform") or platforms.detect_platform(u))
            handle = str(t.get("author_handle") or t.get("handle") or "").strip()
            unique_urls[u] = (plat, handle)

    fetch_fn = profile_meta_fn or fetch_profile_meta_glasser

    def _lookup(entry: Tuple[str, Tuple[str, str]]) -> Tuple[str, Optional[int]]:
        u, (plat, handle) = entry
        try:
            prof = fetch_fn(u, plat, handle=handle, cache_dir=cache_dir, glasser_fn=glasser_fn)
            f = prof.get("followers")
            if isinstance(f, int) and f > 0:
                return u, f
        except Exception:
            pass
        return u, None

    resolved: Dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(unique_urls)))) as pool:
        for u, cnt in pool.map(_lookup, unique_urls.items()):
            if cnt is not None:
                resolved[u] = cnt

    if write_cache and resolved:
        cache.write_cached_followers(list(resolved.items()))

    for t in missing:
        u = _resolve_target_url(t, url_key)
        if u in resolved:
            t[follower_key] = resolved[u]
    return resolved


def stage_glasser_item_metrics(
    items: List[Dict[str, Any]],
    *,
    max_followers: Optional[int] = None,
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    item_metrics_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    max_workers: int = 8,
) -> int:
    """Stage 3 (paid): Fetch missing views/engagement from Glasser creator reels/videos."""
    targets: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        views = normalize.parse_int(it.get("views") or it.get("play_count") or it.get("view_count"))
        if views > 0:
            continue
        followers = it.get("author_followers")
        if max_followers is not None and not (isinstance(followers, int) and 0 < followers < max_followers):
            continue
        aurl = _resolve_target_url(it, "author_url")
        if not aurl:
            continue
        plat = str(it.get("platform") or platforms.detect_platform(aurl) or "facebook").lower()
        targets.setdefault((plat, aurl), []).append(it)

    if not targets:
        return 0

    fetch_fn = item_metrics_fn or fetch_item_metrics_glasser
    by_vid: Dict[str, Dict[str, Any]] = {}
    by_url: Dict[str, Dict[str, Any]] = {}

    def _lookup(key: Tuple[str, str]) -> List[Dict[str, Any]]:
        plat, aurl = key
        try:
            return fetch_fn(aurl, plat, cache_dir=cache_dir, glasser_fn=glasser_fn)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(targets)))) as pool:
        for batch in pool.map(_lookup, targets.keys()):
            for m in batch:
                vid = str(m.get("video_id") or "").strip()
                rurl = str(m.get("url") or "").strip()
                if vid:
                    by_vid[vid] = m
                if rurl:
                    canon = platforms.canonicalize_reel_url(rurl, resolve_redirects=False)
                    if canon:
                        by_url[canon[0]] = m

    updated = 0
    for group in targets.values():
        for it in group:
            vid = str(it.get("video_id") or "").strip()
            rurl = str(it.get("url") or "").strip()
            meta = by_vid.get(vid) or by_url.get(rurl)
            if not meta:
                continue
            if not it.get("creation_time") and meta.get("creation_time"):
                it["creation_time"] = meta["creation_time"]
            if not it.get("audio_title") and meta.get("audio_title"):
                it["audio_title"] = meta["audio_title"]
            for field in ("views", "likes", "comments", "shares"):
                mv = normalize.parse_int(meta.get(field))
                if mv > 0 and normalize.parse_int(it.get(field)) == 0:
                    it[field] = mv
            updated += 1
    return updated


# -- Layer 4: Multi-Stage Assemblers -----------------------------------------

def enrich_creators(
    creators: List[Dict[str, Any]],
    *,
    stages: Sequence[str] = ("cache", "html", "glasser"),
    html_fetcher: Optional[Callable[[str, str], str]] = None,
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    write_cache: bool = True,
    max_workers: int = 6,
) -> Dict[str, int]:
    """Run multi-stage follower enrichment across creators, short-circuiting per stage."""
    remaining = [c for c in creators if isinstance(c, dict)]
    for stage in stages:
        if not remaining:
            break
        if stage == "cache":
            remaining = stage_cache_followers(remaining)
        elif stage == "html":
            remaining = stage_html_followers(
                remaining,
                html_fetcher=html_fetcher,
                write_cache=write_cache,
                max_workers=max_workers,
            )
        elif stage == "glasser":
            stage_glasser_followers(
                remaining,
                cache_dir=cache_dir,
                glasser_fn=glasser_fn,
                write_cache=write_cache,
                max_workers=max_workers,
            )
            remaining = [c for c in remaining if not (normalize.parse_int(c.get("followers")) > 0)]

    resolved: Dict[str, int] = {}
    for c in creators:
        u = _resolve_target_url(c, "url")
        f = normalize.parse_int(c.get("followers"))
        if u and f > 0:
            resolved[u] = f
    return resolved


def enrich_items(
    items: List[Dict[str, Any]],
    *,
    stages: Sequence[str] = ("cache", "html", "html_engagement", "glasser_profile", "glasser_metrics"),
    html_fetcher: Optional[Callable[[str, str], str]] = None,
    engagement_html_fetcher: Optional[Callable[[Dict[str, Any]], str]] = None,
    dom_fetcher: Optional[Callable[[str, str, set[str]], Tuple[str, Sequence[Dict[str, Any]]]]] = None,
    min_views: int = 0,
    max_followers: Optional[int] = None,
    min_likes_enrich: int = 0,
    cache_dir: Optional[Path] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    profile_meta_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    item_metrics_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    write_cache: bool = True,
    max_workers: int = 6,
) -> Dict[str, int]:
    """Run gated multi-stage enrichment on video/reel items (followers, views, engagement)."""
    candidates: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        views = normalize.parse_int(it.get("views") or it.get("play_count") or it.get("view_count"))
        likes = normalize.parse_int(it.get("likes") or it.get("like_count") or it.get("reaction_count"))
        is_candidate = views >= min_views if views > 0 else (min_likes_enrich <= 0 or likes > min_likes_enrich)
        if is_candidate:
            candidates.append(it)

    if not candidates:
        return {}

    resolved_followers: Dict[str, int] = {}
    for stage in stages:
        if stage == "cache":
            stage_cache_followers(candidates, url_key="author_url", follower_key="author_followers")
        elif stage == "html":
            stage_html_followers(
                candidates,
                url_key="author_url",
                follower_key="author_followers",
                html_fetcher=html_fetcher,
                write_cache=write_cache,
                max_workers=max_workers,
            )
        elif stage == "dom" and dom_fetcher is not None:
            resolved_followers.update(
                stage_dom_profile_reels(candidates, dom_fetcher=dom_fetcher, cache_dir=cache_dir)
            )
        elif stage == "html_engagement":
            stage_html_engagement(candidates, html_fetcher=engagement_html_fetcher, max_workers=max_workers)
        elif stage == "glasser_profile":
            resolved_followers.update(
                stage_glasser_followers(
                    candidates,
                    url_key="author_url",
                    follower_key="author_followers",
                    cache_dir=cache_dir,
                    glasser_fn=glasser_fn,
                    profile_meta_fn=profile_meta_fn,
                    write_cache=write_cache,
                    max_workers=max_workers,
                )
            )
        elif stage == "glasser_metrics":
            stage_glasser_item_metrics(
                candidates,
                max_followers=max_followers,
                cache_dir=cache_dir,
                glasser_fn=glasser_fn,
                item_metrics_fn=item_metrics_fn,
                max_workers=max_workers,
            )

    for it in candidates:
        aurl = _resolve_target_url(it, "author_url")
        f = normalize.parse_int(it.get("author_followers"))
        if aurl and f > 0:
            resolved_followers.setdefault(aurl, f)
    return resolved_followers
