"""Facebook reels/video collection across Glasser, Chrome CDP, and public HTML.

Covers:
- Profile reels list (single-page cached & paginated) via Glasser
- Suggested Reels feed inflow & reels-tab enrichment via CDP
- Single-reel engagement via public HTML or CDP
- Single-reel transcript via Glasser
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import html as html_lib
import json
from pathlib import Path
import random
import re
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect import cdp, normalize
from loop.viral_analyzer.glasser import run_glasser_json
from loop.viral_analyzer.utils import slugify

_HASHTAG_RE = re.compile(r"#([\w\u00C0-\u1EF9]+)")
_REEL_ID_RE = re.compile(r"(?:/reel/|/videos/|/shorts/|/video/)(\d+|[A-Za-z0-9_-]{6,})")
_COMPACT_COUNT_LINE_RE = re.compile(r"^\d+(?:[.,]\d+)?[KMB]?$", re.I)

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

_PROFILE_LAST_RUN_AT: Dict[str, float] = {}
_PROFILE_LAST_RUN_LOCK = threading.Lock()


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


def _unwrap_output(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("output"), dict) and "provider" in data:
        return data["output"]
    return data if isinstance(data, dict) else {}


def _extract_hashtags(text: str) -> List[str]:
    seen = set()
    tags: List[str] = []
    for match in _HASHTAG_RE.finditer(text or ""):
        tag = match.group(1).lower()
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


def _pick_text(node: Dict[str, Any]) -> str:
    for key in ("caption", "message", "title", "description", "text"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict) and isinstance(val.get("text"), str) and val["text"].strip():
            return val["text"].strip()
    return ""


def _extract_count_field(obj: Any) -> Optional[int]:
    """Parse int or compact count from scalar or {'count': N} dict."""
    if obj is None or isinstance(obj, bool):
        return None
    if isinstance(obj, dict):
        for k in ("count", "total_count", "value"):
            if k in obj:
                return _extract_count_field(obj[k])
        return None
    if isinstance(obj, (int, float)):
        return int(obj)
    if isinstance(obj, str):
        s = obj.strip()
        if not s:
            return None
        if any(ch in s.upper() for ch in ("K", "M", "B", "TR")):
            val = normalize.parse_compact_count(s)
            return val if val > 0 else None
        return normalize.parse_int(s) or None
    return None


def _pick_author(node: Dict[str, Any], platform: str = "facebook") -> Tuple[str, str, str, Optional[int]]:
    from loop.viral_analyzer.collect.platforms import default_profile_url, social_handle

    node_followers = None
    for fk in ("followers_count", "follower_count", "followers", "subscribers_count"):
        node_followers = _extract_count_field(node.get(fk))
        if node_followers is not None:
            break

    candidates: List[Any] = []
    if isinstance(node.get("actors"), list) and node["actors"]:
        candidates.append(node["actors"][0])
    for key in ("owner", "actor", "author", "user", "creator", "page"):
        if key in node:
            candidates.append(node[key])

    for val in candidates:
        if isinstance(val, dict):
            name = str(val.get("name") or val.get("nickname") or "").strip()
            author_url = str(val.get("url") or val.get("profile_url") or "").strip()
            handle = str(val.get("username") or val.get("unique_id") or "").strip()
            if not handle and author_url:
                sh = social_handle(author_url)[0]
                if sh and sh not in {"unknown", "profile.php"}:
                    handle = sh
            if not handle:
                handle = str(val.get("id") or name).strip()
            if not author_url and handle:
                author_url = default_profile_url(platform, handle)
            followers = node_followers
            for fk in ("followers_count", "follower_count", "followers", "subscribers_count", "fan_count"):
                c = _extract_count_field(val.get(fk))
                if c is not None:
                    followers = c
                    break
            if name or handle:
                return name or handle, handle or name, author_url, followers
        elif isinstance(val, str) and val.strip():
            s = val.strip()
            return s, s, default_profile_url(platform, s), node_followers
    aname = str(node.get("author_name") or "").strip()
    ahandle = str(node.get("author_handle") or "").strip()
    aurl = str(node.get("author_url") or "").strip()
    if not aurl and ahandle:
        aurl = default_profile_url(platform, ahandle)
    return aname, ahandle, aurl, node_followers


def _pick_audio(node: Dict[str, Any]) -> str:
    for key in ("audio", "music", "original_audio", "sound"):
        val = node.get(key)
        if isinstance(val, dict):
            title = str(val.get("title") or val.get("music_name") or val.get("name") or "").strip()
            if title:
                return title
        elif isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _looks_like_video_node(node: Dict[str, Any]) -> bool:
    if any(
        k in node
        for k in (
            "play_count",
            "view_count",
            "video_view_count",
            "playable_url",
            "playable_url_quality_hd",
            "is_reel",
            "reel_id",
            "video_id",
        )
    ):
        return True
    url = str(node.get("url") or node.get("permalink_url") or node.get("reel_url") or "")
    return bool(_REEL_ID_RE.search(url))


def _merge_reel_record(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Merge richer metadata/metrics from a second capture of the same reel."""
    merged = dict(existing)
    for key in ("caption", "author_name", "author_handle", "author_url", "audio_title", "creation_time"):
        if not merged.get(key) and incoming.get(key):
            merged[key] = incoming[key]
    if merged.get("author_followers") is None and incoming.get("author_followers") is not None:
        merged["author_followers"] = incoming["author_followers"]
    if merged.get("duration_sec") is None and incoming.get("duration_sec") is not None:
        merged["duration_sec"] = incoming["duration_sec"]
    for metric in ("views", "likes", "comments", "shares"):
        merged[metric] = max(int(merged.get(metric) or 0), int(incoming.get(metric) or 0))
    if incoming.get("hashtags"):
        seen = set(merged.get("hashtags") or [])
        merged["hashtags"] = list(merged.get("hashtags") or []) + [
            t for t in incoming["hashtags"] if t not in seen
        ]
    if existing.get("source") == "dom" and incoming.get("source") == "graphql":
        merged["source"] = "graphql"
    return merged


def _extract_fb_story_video_id(node: Dict[str, Any]) -> Optional[str]:
    """Extract numeric reel/video ID from a Facebook story/media node."""
    for url_key in ("url", "permalink_url", "reel_url"):
        raw_url = str(node.get(url_key) or "").strip()
        if raw_url:
            m = _REEL_ID_RE.search(raw_url)
            if m and m.group(1).isdigit():
                return m.group(1)
    for id_key in ("video_id", "reel_id", "id"):
        val = str(node.get(id_key) or "").strip()
        if val.isdigit():
            return val
    for att in (node.get("attachments") or []):
        if not isinstance(att, dict):
            continue
        for sub_key in ("media", "target"):
            sub = att.get(sub_key)
            if isinstance(sub, dict):
                sid = str(sub.get("id") or sub.get("video_id") or "").strip()
                if sid.isdigit():
                    return sid
    return None


def extract_reels_from_graphql(raw_text: str, platform: str = "facebook") -> List[Dict[str, Any]]:
    """Parse Facebook GraphQL (including `for (;;);` & NDJSON) or JSON payloads into reel dicts."""
    from loop.viral_analyzer.collect.platforms import canonicalize_reel_url, fallback_video_url

    if not raw_text or not raw_text.strip():
        return []

    parsed_roots: List[Any] = []
    cleaned = raw_text.lstrip()
    if cleaned.startswith("for (;;);"):
        cleaned = cleaned[len("for (;;);"):].lstrip()

    try:
        parsed_roots.append(json.loads(cleaned))
    except json.JSONDecodeError:
        for line in cleaned.splitlines():
            line_s = line.strip()
            if not line_s:
                continue
            if line_s.startswith("for (;;);"):
                line_s = line_s[len("for (;;);"):].lstrip()
            try:
                parsed_roots.append(json.loads(line_s))
            except json.JSONDecodeError:
                continue

    by_id: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    def _record(item: Dict[str, Any]) -> None:
        vid = item["video_id"]
        if vid in by_id:
            by_id[vid] = _merge_reel_record(by_id[vid], item)
        else:
            by_id[vid] = item
            order.append(vid)

    def _walk(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                _walk(item)
            return
        if not isinstance(obj, dict):
            return

        is_fb_story = platform == "facebook" and (
            isinstance(obj.get("actors"), list)
            or isinstance(obj.get("feedback"), dict)
            or isinstance(obj.get("attachments"), list)
        )
        if _looks_like_video_node(obj) or is_fb_story:
            raw_url = str(obj.get("url") or obj.get("permalink_url") or obj.get("reel_url") or "").strip()
            canon = canonicalize_reel_url(raw_url, resolve_redirects=False) if raw_url else None
            url = canon[0] if canon else ""
            if platform == "facebook":
                raw_id = _extract_fb_story_video_id(obj) or ""
                if not url and raw_id:
                    url = fallback_video_url("facebook", raw_id)
            else:
                raw_id = str(obj.get("video_id") or obj.get("reel_id") or obj.get("id") or "").strip()
                if not raw_id and url:
                    m = _REEL_ID_RE.search(url)
                    if m:
                        raw_id = m.group(1)
                if not url and raw_id:
                    url = fallback_video_url(platform, raw_id)

            if raw_id and url:
                caption = _pick_text(obj)
                author_name, author_handle, author_url, author_followers = _pick_author(obj, platform=platform)
                feedback = obj.get("feedback") if isinstance(obj.get("feedback"), dict) else {}
                video_obj = obj.get("video") if isinstance(obj.get("video"), dict) else {}

                views = None
                for raw_v in (
                    obj.get("play_count"),
                    obj.get("view_count"),
                    obj.get("video_view_count"),
                    obj.get("views"),
                    obj.get("play_count_reduced"),
                    normalize.dig(obj, "video_view_count_renderer.view_count"),
                    feedback.get("video_view_count"),
                    video_obj.get("play_count"),
                ):
                    parsed_v = _extract_count_field(raw_v)
                    if parsed_v is not None:
                        views = parsed_v
                        break

                likes = None
                for raw_l in (
                    normalize.dig(obj, "unified_reactors.count"),
                    normalize.dig(feedback, "unified_reactors.count"),
                    normalize.dig(obj, "likers.count"),
                    normalize.dig(feedback, "likers.count"),
                    obj.get("reaction_count"),
                    feedback.get("reaction_count"),
                    obj.get("like_count"),
                    obj.get("digg_count"),
                    obj.get("likes"),
                ):
                    parsed_l = _extract_count_field(raw_l)
                    if parsed_l is not None:
                        likes = parsed_l
                        break

                comments = None
                for raw_c in (
                    obj.get("total_comment_count"),
                    feedback.get("total_comment_count"),
                    obj.get("comment_count"),
                    feedback.get("comment_count"),
                    obj.get("comments"),
                ):
                    parsed_c = _extract_count_field(raw_c)
                    if parsed_c is not None:
                        comments = parsed_c
                        break

                shares = None
                for raw_s in (
                    obj.get("share_count"),
                    feedback.get("share_count"),
                    obj.get("share_count_reduced"),
                    feedback.get("share_count_reduced"),
                    obj.get("shares"),
                ):
                    parsed_s = _extract_count_field(raw_s)
                    if parsed_s is not None:
                        shares = parsed_s
                        break

                duration = obj.get("playable_duration_in_ms")
                duration_sec = round(float(duration) / 1000.0, 2) if isinstance(duration, (int, float)) else obj.get("duration_sec")

                _record({
                    "video_id": raw_id,
                    "url": url,
                    "platform": canon[1] if canon else platform,
                    "caption": caption,
                    "author_name": author_name,
                    "author_handle": author_handle,
                    "author_url": author_url,
                    "author_followers": author_followers,
                    "audio_title": _pick_audio(obj),
                    "hashtags": _extract_hashtags(caption),
                    "views": views or 0,
                    "likes": likes or 0,
                    "comments": comments or 0,
                    "shares": shares or 0,
                    "creation_time": obj.get("creation_time") or obj.get("publish_time") or obj.get("created_at"),
                    "duration_sec": duration_sec,
                    "source": "graphql",
                })

        for val in obj.values():
            if isinstance(val, (dict, list)):
                _walk(val)

    for root in parsed_roots:
        _walk(root)
    return [by_id[vid] for vid in order]


def _dom_snapshot(client: Any) -> Dict[str, Any]:
    expr = (
        "(() => ({"
        "url: location.href,"
        "title: document.title || '',"
        "bodyText: (document.body && document.body.innerText ? document.body.innerText.slice(0, 1500) : '')"
        "}))()"
    )
    res = client.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
    val = (res.get("result") or {}).get("value")
    return val if isinstance(val, dict) else {}


def _extract_dom_reel_counts(body_text: str) -> Tuple[int, int, int]:
    """Extract (likes, comments, shares) from Facebook Reels DOM text near 'Follow'."""
    lines = [ln.strip() for ln in (body_text or "").splitlines() if ln.strip()]
    for idx, ln in enumerate(lines):
        if ln in {"Follow", "Theo dõi"} and idx >= 5:
            window = [x for x in lines[max(0, idx - 6):idx] if _COMPACT_COUNT_LINE_RE.match(x)]
            if len(window) >= 3:
                vals = [_extract_count_field(x) or 0 for x in window[-3:]]
                return vals[0], vals[1], vals[2]
    return 0, 0, 0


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
        out = _unwrap_output(data)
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


def fetch_inflow_via_cdp(
    channel: Any,
    config: Any,
    *,
    run_dir: Optional[Path] = None,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Scan up to `config.target_reels` suggested reels for one channel with per-profile lock."""
    from loop.viral_analyzer.collect.platforms import canonicalize_reel_url

    profile_key = channel.profile_key
    scanned_at = datetime.now(timezone.utc).isoformat()
    reels_by_id: Dict[str, Dict[str, Any]] = {}
    status = "ok"
    error_msg: Optional[str] = None
    spawned_proc: Optional[subprocess.Popen[bytes]] = None
    client: Optional[Any] = None

    with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{profile_key}"):
        with _PROFILE_LAST_RUN_LOCK:
            prev_ts = _PROFILE_LAST_RUN_AT.get(profile_key)
        if prev_ts is not None and config.channel_cooldown_sec > 0:
            elapsed = time.monotonic() - prev_ts
            remaining = config.channel_cooldown_sec - elapsed
            if remaining > 0:
                sleep_fn(remaining)

        try:
            if cdp_factory is not None:
                ws_url = channel.cdp_url or f"ws://127.0.0.1:{channel.cdp_port or 9222}/devtools/page/mock"
                client = cdp_factory(ws_url)
            else:
                ws_url, spawned_proc = cdp.ensure_browser(channel, config)
                client = cdp.CDPClient(ws_url, timeout=15.0)

            client.call("Page.enable")
            client.call("Network.enable")
            client.call("Runtime.enable")
            client.call("Page.navigate", {"url": channel.resolved_feed_url}, timeout=25.0)
            sleep_fn(max(3.0, config.min_dwell_sec))

            if config.pause_before_scan:
                input(
                    f"[{channel.channel_id}] Verify login / Page identity in browser, then press Enter to scan..."
                )

            try:
                ssr_res = client.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "Array.from(document.querySelectorAll('script[type=\"application/json\"]'))"
                            ".map(s => s.textContent || '')"
                            ".filter(t => t.includes('video_feed_unit_feed') || t.includes('short_form_video_context'))"
                        ),
                        "returnByValue": True,
                    },
                )
                for ssr_json in (ssr_res.get("result") or {}).get("value") or []:
                    for item in extract_reels_from_graphql(str(ssr_json), platform=channel.platform):
                        vid = item["video_id"]
                        if vid in reels_by_id:
                            reels_by_id[vid] = _merge_reel_record(reels_by_id[vid], item)
                        else:
                            item["position"] = len(reels_by_id) + 1
                            reels_by_id[vid] = item
            except Exception:
                pass

            request_urls: Dict[str, str] = {}
            stagnant = 0

            while len(reels_by_id) < config.target_reels and stagnant < config.max_stagnant_steps:
                events = client.poll_events(wait_sec=0.3) if hasattr(client, "poll_events") else client.drain_events()
                before_count = len(reels_by_id)

                for ev in events:
                    method = ev.get("method")
                    params = ev.get("params") or {}
                    if method == "Network.responseReceived":
                        resp = params.get("response") or {}
                        req_id = params.get("requestId")
                        url = str(resp.get("url") or "")
                        if req_id and ("graphql" in url or "feed" in url or "aweme" in url or "reels" in url):
                            request_urls[str(req_id)] = url
                    elif method == "Network.loadingFinished":
                        req_id = str(params.get("requestId") or "")
                        if req_id in request_urls:
                            try:
                                body_res = client.call("Network.getResponseBody", {"requestId": req_id})
                                body_text = body_res.get("body") or ""
                                if body_res.get("base64Encoded"):
                                    body_text = base64.b64decode(body_text).decode("utf-8", errors="replace")
                                for item in extract_reels_from_graphql(body_text, platform=channel.platform):
                                    vid = item["video_id"]
                                    if vid in reels_by_id:
                                        reels_by_id[vid] = _merge_reel_record(reels_by_id[vid], item)
                                    else:
                                        item["position"] = len(reels_by_id) + 1
                                        reels_by_id[vid] = item
                            except Exception:
                                pass

                snap = _dom_snapshot(client)
                cur_url = str(snap.get("url") or "")
                challenge = cdp.detect_auth_or_challenge(cur_url, str(snap.get("bodyText") or ""))
                if challenge:
                    status = challenge
                    error_msg = f"Stopped safely on {challenge} at {cur_url}"
                    break

                canon = canonicalize_reel_url(cur_url, resolve_redirects=False)
                if canon:
                    dom_url, dom_plat = canon
                    m = _REEL_ID_RE.search(dom_url)
                    dom_vid = m.group(1) if m else hashlib.sha256(dom_url.encode("utf-8")).hexdigest()[:12]
                    dom_likes, dom_comments, dom_shares = _extract_dom_reel_counts(str(snap.get("bodyText") or ""))
                    if dom_vid not in reels_by_id:
                        reels_by_id[dom_vid] = {
                            "video_id": dom_vid,
                            "url": dom_url,
                            "platform": dom_plat,
                            "caption": str(snap.get("title") or "").strip(),
                            "author_name": "",
                            "author_handle": "",
                            "author_url": "",
                            "author_followers": None,
                            "audio_title": "",
                            "hashtags": _extract_hashtags(str(snap.get("title") or "")),
                            "views": 0,
                            "likes": dom_likes,
                            "comments": dom_comments,
                            "shares": dom_shares,
                            "creation_time": None,
                            "duration_sec": None,
                            "source": "dom",
                            "position": len(reels_by_id) + 1,
                        }
                    else:
                        rec = reels_by_id[dom_vid]
                        if dom_likes > int(rec.get("likes") or 0):
                            rec["likes"] = dom_likes
                        if dom_comments > int(rec.get("comments") or 0):
                            rec["comments"] = dom_comments
                        if dom_shares > int(rec.get("shares") or 0):
                            rec["shares"] = dom_shares

                if len(reels_by_id) >= config.target_reels:
                    break

                stagnant = 0 if len(reels_by_id) > before_count else (stagnant + 1)

                for key_type in ("keyDown", "keyUp"):
                    client.call(
                        "Input.dispatchKeyEvent",
                        {"type": key_type, "key": "ArrowDown", "code": "ArrowDown", "windowsVirtualKeyCode": 40},
                    )
                dwell = random.uniform(config.min_dwell_sec, max(config.min_dwell_sec, config.max_dwell_sec))
                sleep_fn(dwell)

        except Exception as exc:
            status = "error"
            error_msg = str(exc)
        finally:
            with _PROFILE_LAST_RUN_LOCK:
                _PROFILE_LAST_RUN_AT[profile_key] = time.monotonic()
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

    reels = list(reels_by_id.values())[: config.target_reels]
    capture = {
        "channel_id": channel.channel_id,
        "topic": channel.topic,
        "platform": channel.platform,
        "handle": channel.handle or channel.channel_id,
        "profile_key": profile_key,
        "status": status,
        "error": error_msg,
        "scanned_at": scanned_at,
        "reel_count": len(reels),
        "reels": reels,
    }
    if run_dir is not None:
        snap_path = Path(run_dir) / "snapshots" / f"{slugify(channel.channel_id)}.json"
        runtime.atomic_write_json(snap_path, capture)
    return capture


def enrich_reels_via_cdp(
    captures: List[Dict[str, Any]],
    channels: List[Any],
    config: Any,
    *,
    min_views: int = 0,
    max_followers: Optional[int] = None,
    min_likes_enrich: int = 500,
    cache_dir: Optional[Path] = None,
    cdp_factory: Optional[Callable[[str], Any]] = None,
) -> Dict[str, int]:
    """Primary ($0) enrichment via logged-in Chrome CDP on each creator's Reels tab."""
    from loop.viral_analyzer.collect import enrichment

    del max_followers
    if not channels:
        return {}

    by_channel = {c.channel_id: c for c in channels}
    default_ch = channels[0]

    author_jobs: Dict[str, Tuple[Any, List[Dict[str, Any]], set[str]]] = {}
    for cap in captures:
        plat = str(cap.get("platform") or "facebook").lower()
        if plat != "facebook":
            continue
        ch = by_channel.get(str(cap.get("channel_id") or ""), default_ch)
        for reel in cap.get("reels") or []:
            if not isinstance(reel, dict):
                continue
            views = normalize.parse_int(reel.get("views") or reel.get("play_count") or reel.get("view_count"))
            likes = normalize.parse_int(reel.get("likes") or reel.get("like_count") or reel.get("reaction_count"))
            if views > 0:
                is_candidate = views >= min_views
            else:
                is_candidate = min_likes_enrich <= 0 or likes > min_likes_enrich
            if not is_candidate:
                continue
            if reel.get("author_followers") is not None and views > 0:
                continue
            aurl = enrichment.normalize_author_url(
                str(reel.get("author_url") or ""), plat, str(reel.get("author_handle") or "")
            )
            if not aurl:
                continue
            if aurl not in author_jobs:
                author_jobs[aurl] = (ch, [], set())
            author_jobs[aurl][1].append(reel)
            vid = str(reel.get("video_id") or "").strip()
            if vid:
                author_jobs[aurl][2].add(vid)

    if not author_jobs:
        return {}

    resolved_followers: Dict[str, int] = {}
    buckets: Dict[str, List[Tuple[str, List[Dict[str, Any]], set[str]]]] = {}

    for aurl, (ch, reels_list, vids) in author_jobs.items():
        cache_file: Optional[Path] = None
        if cache_dir is not None:
            digest = hashlib.sha256(aurl.encode("utf-8")).hexdigest()[:20]
            cache_file = Path(cache_dir) / f"cdp_{digest}.json"
            if cache_file.exists():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    foll = cached.get("followers")
                    vmap = cached.get("views_by_vid") or {}
                    if isinstance(foll, int) and foll > 0:
                        resolved_followers[aurl] = foll
                    for r in reels_list:
                        if r.get("author_followers") is None and isinstance(foll, int) and foll > 0:
                            r["author_followers"] = foll
                        vid = str(r.get("video_id") or "")
                        if normalize.parse_int(r.get("views")) == 0 and vid in vmap:
                            r["views"] = int(vmap[vid])
                    continue
                except Exception:
                    pass
        buckets.setdefault(ch.channel_id, []).append((aurl, reels_list, vids))

    if not buckets:
        return resolved_followers

    lock = threading.Lock()
    js_extract = """(() => {
      const body = (document.body && document.body.innerText) || '';
      const links = Array.from(document.querySelectorAll('a[href*="/reel/"]')).map(a => ({
        href: a.getAttribute('href') || '',
        text: (a.innerText || '').trim()
      }));
      return {url: location.href, header: body.slice(0, 600), bodyText: body.slice(0, 1500), links};
    })()"""

    def _run_bucket(ch_id: str, jobs: List[Tuple[str, List[Dict[str, Any]], set[str]]]) -> None:
        ch = by_channel.get(ch_id, default_ch)
        with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{ch.profile_key}"):
            spawned_proc: Optional[subprocess.Popen[bytes]] = None
            client: Optional[Any] = None
            try:
                if cdp_factory is not None:
                    client = cdp_factory(ch.cdp_url or f"ws://127.0.0.1:{ch.cdp_port or 9222}/devtools/page/mock")
                else:
                    ws_url, spawned_proc = cdp.ensure_browser(ch, config)
                    client = cdp.CDPClient(ws_url, timeout=15.0)
                client.call("Page.enable")
                client.call("Runtime.enable")

                for aurl, reels_list, vids in jobs:
                    try:
                        tab_url = enrichment.build_profile_reels_tab_url("facebook", aurl)
                        client.call("Page.navigate", {"url": tab_url}, timeout=20.0)
                        time.sleep(2.5)
                        res = client.call("Runtime.evaluate", {"expression": js_extract, "returnByValue": True}, timeout=10.0)
                        val = (res.get("result") or {}).get("value") or {}
                        if cdp.detect_auth_or_challenge(str(val.get("url") or ""), str(val.get("bodyText") or "")):
                            break
                        foll, vmap = enrichment.parse_profile_reels_from_dom("facebook", str(val.get("header") or ""), val.get("links") or [])
                        if vids and not any(v in vmap for v in vids):
                            client.call("Runtime.evaluate", {"expression": "window.scrollBy(0, 1200)"})
                            time.sleep(1.2)
                            res2 = client.call("Runtime.evaluate", {"expression": js_extract, "returnByValue": True}, timeout=10.0)
                            val2 = (res2.get("result") or {}).get("value") or {}
                            foll2, vmap2 = enrichment.parse_profile_reels_from_dom("facebook", str(val2.get("header") or ""), val2.get("links") or [])
                            foll = foll or foll2
                            vmap.update(vmap2)

                        if foll is not None and foll > 0:
                            with lock:
                                resolved_followers[aurl] = foll
                        for r in reels_list:
                            if r.get("author_followers") is None and foll is not None and foll > 0:
                                r["author_followers"] = foll
                            vid = str(r.get("video_id") or "")
                            if normalize.parse_int(r.get("views")) == 0 and vid in vmap:
                                r["views"] = vmap[vid]

                        if cache_dir is not None and (foll is not None or vmap):
                            digest = hashlib.sha256(aurl.encode("utf-8")).hexdigest()[:20]
                            runtime.atomic_write_json(
                                Path(cache_dir) / f"cdp_{digest}.json",
                                {"author_url": aurl, "followers": foll, "views_by_vid": vmap},
                            )
                    except Exception:
                        continue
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

    workers = max(1, min(config.max_workers, len(buckets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_run_bucket, ch_id, jobs) for ch_id, jobs in buckets.items()]
        for fut in futs:
            fut.result()

    return resolved_followers


fetch_via_cdp = fetch_inflow_via_cdp


def fetch_engagement_via_html(url: str, *, timeout: float = 5.0) -> Dict[str, Any]:
    """Fetch engagement counts for a single Facebook reel/video via $0 public HTML."""
    from loop.viral_analyzer.collect import enrichment

    html = enrichment.fetch_item_public_html({"url": url, "platform": "facebook"}, timeout=timeout)
    return parse_engagement_from_html(html) if html else {}


def fetch_engagement_via_cdp(
    url: str,
    channel: Any,
    config: Any,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Open a single Facebook reel URL via CDP and extract SSR engagement counts."""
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
        client.call("Page.navigate", {"url": url}, timeout=20.0)
        sleep_fn(1.8)
        res = client.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "Array.from(document.querySelectorAll('script[type=\"application/json\"]'))"
                    ".map(s => s.textContent || '')"
                    ".filter(t => t.includes('unified_reactors') || t.includes('total_comment_count'))"
                    ".join('\\n')"
                ),
                "returnByValue": True,
            },
            timeout=10.0,
        )
        blob = str((res.get("result") or {}).get("value") or "")
        return parse_engagement_from_html(blob)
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


def fetch_transcript_via_glasser(
    url: str,
    *,
    video_id: Optional[str] = None,
    cache_dir: Optional[Path] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch speech transcript for a Facebook video/reel via Glasser ScrapeCreators."""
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
        out = _unwrap_output(data)
        return str(out.get("transcript") or "").strip()

    from loop.viral_analyzer.video_research.transcriber.glasser import fetch_reel_transcript

    return fetch_reel_transcript(url, video_id=video_id, timeout=timeout, ctx=ctx)


METHODS: Dict[str, Callable[..., Any]] = {
    "glasser": fetch_via_glasser,
    "cdp": fetch_via_cdp,
    "html": fetch_engagement_via_html,
}


def fetch(*args: Any, method: str = "glasser", **kwargs: Any) -> Any:
    """Dispatch Facebook reels/video collection to the requested method."""
    fn = METHODS.get(method)
    if fn is None:
        raise ValueError(f"Unsupported method {method!r}; available: {sorted(METHODS)}")
    return fn(*args, **kwargs)
