"""Collection helpers for cross-platform keyword search and follower enrichment."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse
import urllib.request

from loop.agent import decisions
from loop.agent.agent import resolve_effective_agent_mode, run_agent_prompt
from loop.errors import ErrorAggregator, handle_glasser_error
from loop.viral_analyzer import cache, glasser, runtime
from loop.viral_analyzer.collect import enrichment, normalize, platforms
from loop.viral_analyzer.research.contracts import TIME_RANGE_TIKTOK_SEARCH, normalize_time_range
from loop.viral_analyzer.research.keyword import config
from loop.viral_analyzer.research.keyword import prompt as prompt_lib
from loop.viral_analyzer.utils import (
    parse_json_object as _parse_json_object,
    video_duration_sec as _video_duration_sec,
)


def _is_renderable_thumb(thumb: str) -> bool:
    u = (thumb or "").strip()
    return (
        bool(u)
        and "lookaside.fbsbx.com" not in u
        and "encrypted-tbn" not in u
        and not u.startswith(("data:image/heic", "data:image/heif"))
    )


_THUMB_EXT = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _save_thumb_blob(raw: bytes, ct: str) -> str:
    """Store thumbnail bytes in object storage and return /api/thumb/ URL; fall back to data URI."""
    ext = _THUMB_EXT.get(ct, "jpg")
    mime = "image/jpeg" if ct == "image/jpg" else ct
    key = f"{hashlib.sha256(raw).hexdigest()[:24]}.{ext}"
    try:
        if runtime.put_blob(f"thumbs/{key}", raw, mime):
            return f"/api/thumb/{key}"
    except Exception:
        pass
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _inline_thumb_url(thumb: str, timeout: float = 4.0) -> str:
    """Convert crawler-only (lookaside.fbsbx.com) or expiring (tiktokcdn/fbcdn) URLs into stored blob URLs."""
    u = (thumb or "").strip()
    if not u or u.startswith("data:"):
        return u
    yt_m = re.match(r"^(https?://i\.ytimg\.com/vi/[A-Za-z0-9_-]{11}/)(?:mqdefault|default|([123]))\.jpg(?:\?.*)?$", u)
    if yt_m:
        return f"{yt_m.group(1)}{'hq' + yt_m.group(2) if yt_m.group(2) else 'hqdefault'}.jpg"
    is_lookaside = "lookaside.fbsbx.com" in u
    is_expiring = "-sign.tiktokcdn" in u or ".fbcdn.net" in u
    if not (is_lookaside or is_expiring):
        return u
    ua = "facebookexternalhit/1.1" if is_lookaside else "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    try:
        req = urllib.request.Request(u, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            raw = resp.read(524_288)
        if ct in ("image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif") and raw:
            return _save_thumb_blob(raw, ct)
    except Exception:
        pass
    return "" if (is_lookaside or is_expiring) else u


def _thumb_dedupe_key(thumb: str) -> str:
    u = (thumb or "").strip()
    if not u or u.startswith("data:"):
        return u
    yt_m = re.match(r"^(https?://i\.ytimg\.com/vi/[A-Za-z0-9_-]{11}/)(?:mqdefault|default|([123]))\.jpg(?:\?.*)?$", u)
    if yt_m:
        return f"{yt_m.group(1)}{'hq' + yt_m.group(2) if yt_m.group(2) else 'hqdefault'}.jpg"
    p = urlparse(u)
    if any(p.netloc.endswith(d) for d in ("tiktokcdn.com", "tiktokcdn-us.com", "cdninstagram.com", "fbcdn.net")):
        return p.path or u
    return u


def _fetch_channel_public_info(
    url: str,
    platform: str,
    existing_thumbs: set[str],
    need_videos: int,
    timeout: float = 4.0,
) -> Tuple[int, List[Dict[str, Any]]]:
    """Single HTML fetch extracting both public follower count and up to `need_videos` thumbnails."""
    if not url or not url.startswith("http"):
        return 0, []
    is_yt = platform == "youtube" or "youtube.com" in url
    plat = "youtube" if is_yt else platform
    html = enrichment.fetch_public_html(url, plat, timeout=timeout, need_full=need_videos > 0)
    if not html:
        return 0, []
    count = enrichment.parse_followers_from_html(plat, html)
    videos = enrichment.parse_top_videos_from_html(
        plat,
        html,
        url,
        existing_thumbs,
        need_videos,
        thumb_dedupe_fn=_thumb_dedupe_key,
        thumb_renderable_fn=_is_renderable_thumb,
        inline_thumb_fn=_inline_thumb_url,
    )
    return count, videos


def _enrich_creator_followers(creators: List[Dict[str, Any]]) -> None:
    """Batch-read cached followers + top_videos, fetch missing in one HTML pass, and batch-upsert."""
    missing = [c for c in creators if not c.get("followers") and c.get("url")]
    if not missing:
        return
    urls = [c["url"] for c in missing]
    cached_map = cache.read_cached_followers(urls)
    cached_vids_map = cache.read_cached_creator_top_videos(urls)
    for c in missing:
        hit = cached_map.get(c["url"])
        if hit:
            c["followers"] = hit
        if cached_vids_map.get(c["url"]):
            cur = [v for v in (c.get("top_videos") or []) if isinstance(v, dict)]
            c["top_videos"] = _merge_top_videos(cur, cached_vids_map[c["url"]])

    still_missing = [c for c in missing if not c.get("followers")]
    if not still_missing:
        return

    def _fetch_one(c: Dict[str, Any]) -> Tuple[int, List[Dict[str, Any]]]:
        cur = [v for v in (c.get("top_videos") or []) if isinstance(v, dict)]
        existing = {str(v.get("thumbnail_url") or "").strip() for v in cur if v.get("thumbnail_url")}
        return _fetch_channel_public_info(c["url"], str(c.get("platform") or ""), existing, max(0, 3 - len(existing)))

    new_followers: List[Tuple[str, int]] = []
    new_videos: List[Tuple[str, List[Dict[str, Any]]]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(still_missing))) as fpool:
        for c, (cnt, extra_vids) in zip(still_missing, fpool.map(_fetch_one, still_missing)):
            if cnt > 0:
                c["followers"] = cnt
                new_followers.append((c["url"], cnt))
            if extra_vids:
                cur = [v for v in (c.get("top_videos") or []) if isinstance(v, dict)]
                merged = _merge_top_videos(cur, extra_vids)
                c["top_videos"] = merged
                with_thumb = [v for v in merged if v.get("thumbnail_url")]
                if with_thumb:
                    new_videos.append((c["url"], with_thumb[:3]))

    if new_followers:
        cache.write_cached_followers(new_followers)
    if new_videos:
        cache.write_cached_creator_top_videos(new_videos)


def _youtube_video_id(url: str) -> str:
    m = re.search(r"(?:youtube\.com/(?:watch\?v=|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else ""


def _extract_frames_from_file(
    vid_file: Path,
    video_url: str,
    existing_thumbs: set[str],
    need: int,
    title: str = "",
) -> List[Dict[str, Any]]:
    """Extract up to `need` JPEG data-URI frames at ~1s, midpoint, and near-end from a local video file."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or need <= 0 or not vid_file.is_file():
        return []
    dur = _video_duration_sec(vid_file)
    timestamps = (
        (round(min(1.0, dur * 0.1), 2), round(dur * 0.5, 2), round(max(0.0, dur - 0.1), 2))
        if dur > 1.5
        else (1, 3, 6)
    )
    found: List[Dict[str, Any]] = []
    for sec in timestamps:
        if len(found) >= need:
            break
        try:
            ff = subprocess.run(
                [
                    ffmpeg, "-y", "-ss", str(sec), "-i", str(vid_file),
                    "-frames:v", "1", "-vf", "scale=480:-1", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
                ],
                capture_output=True,
                timeout=8.0,
                check=False,
            )
            if ff.returncode == 0 and ff.stdout:
                thumb_url = _save_thumb_blob(ff.stdout, "image/jpeg")
                if thumb_url not in existing_thumbs:
                    existing_thumbs.add(thumb_url)
                    found.append({"title": title, "url": video_url, "thumbnail_url": thumb_url, "views": 0})
        except Exception:
            continue
    return found


def _extract_reel_takes_via_glasser(
    creator_url: str,
    platform: str,
    existing_thumbs: set[str],
    need: int,
    timeout: float = 20.0,
) -> List[Dict[str, Any]]:
    """Download 1 reel via Glasser profile videos/reels (TikTok or Facebook) and extract up to `need` frames."""
    if need <= 0 or not shutil.which("ffmpeg"):
        return []
    is_tt = platform == "tiktok" or "tiktok.com" in (creator_url or "")
    is_fb = platform == "facebook" or "facebook.com" in (creator_url or "")
    if not (is_tt or is_fb):
        return []
    glasser.ensure_glasser_env()
    if not glasser.check_glasser_key()[0]:
        return []

    candidates: List[Tuple[str, str, str]] = []
    if is_tt:
        m = re.search(r"tiktok\.com/@([^/?#]+)", creator_url or "")
        if not m:
            return []
        handle = m.group(1)
        data, _, _ = glasser.run_glasser_json(
            "scrapecreators", "/v3/tiktok/profile/videos", 4,
            {"handle": handle, "sort_by": "latest"}, None,
        )
        for item in ((data or {}).get("aweme_list") or [] if isinstance(data, dict) else []):
            if not isinstance(item, dict):
                continue
            vid_obj = item.get("video") or {}
            play_urls = ((vid_obj.get("play_addr") or {}).get("url_list") or []) + ((vid_obj.get("download_addr") or {}).get("url_list") or [])
            mp4_url = next((u for u in play_urls if isinstance(u, str) and u.startswith("http")), "")
            if mp4_url:
                aweme_id = str(item.get("aweme_id") or item.get("id") or "")
                reel_url = f"https://www.tiktok.com/@{handle}/video/{aweme_id}" if aweme_id else creator_url
                candidates.append((mp4_url, reel_url, str(item.get("desc") or "")[:140]))
    else:
        data, _, _ = glasser.run_glasser_json(
            "scrapecreators", "/v1/facebook/profile/reels", 2,
            {"url": creator_url}, None,
        )
        for item in ((data or {}).get("reels") or [] if isinstance(data, dict) else []):
            if not isinstance(item, dict):
                continue
            mp4_url = str(item.get("video_url") or "")
            if mp4_url.startswith("http"):
                reel_url = str(item.get("url") or creator_url)
                candidates.append((mp4_url, reel_url, str(item.get("description") or "")[:140]))

    found: List[Dict[str, Any]] = []
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.tiktok.com/" if is_tt else "https://www.facebook.com/"}
    for mp4_url, reel_url, title in candidates:
        if len(found) >= need:
            break
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                mp4_path = Path(tmpdir) / "reel.mp4"
                req = urllib.request.Request(mp4_url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    mp4_path.write_bytes(resp.read(52_428_800))
                found.extend(_extract_frames_from_file(mp4_path, reel_url, existing_thumbs, need - len(found), title=title))
        except Exception:
            continue
    return found


def _extract_video_frame_takes(
    video_url: str,
    existing_thumbs: set[str],
    need: int,
    timeout: float = 15.0,
) -> List[Dict[str, Any]]:
    """Extract up to `need` image takes from a video or reel URL (YouTube frames or yt-dlp+ffmpeg)."""
    if not video_url or not video_url.startswith("http") or need <= 0:
        return []
    vid = _youtube_video_id(video_url)
    if vid:
        found: List[Dict[str, Any]] = []
        for idx in (1, 2, 3):
            thumb = f"https://i.ytimg.com/vi/{vid}/hq{idx}.jpg"
            if thumb in existing_thumbs:
                continue
            existing_thumbs.add(thumb)
            found.append({"title": "", "url": video_url, "thumbnail_url": thumb, "views": 0})
            if len(found) >= need:
                break
        return found

    if any(seg in video_url for seg in ("/posts/", "/photos/")):
        return []
    yt_dlp = shutil.which("yt-dlp")
    if not yt_dlp or not shutil.which("ffmpeg"):
        return []
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_tpl = str(Path(tmpdir) / "vid.%(ext)s")
            subprocess.run(
                [
                    yt_dlp, "--no-warnings", "--playlist-items", "1",
                    "-f", "mp4/best", "--max-filesize", "50M", "-o", out_tpl, video_url,
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            vid_file = next((p for p in Path(tmpdir).glob("vid.*") if p.is_file() and not p.name.endswith(".part")), None)
            if not vid_file:
                return []
            return _extract_frames_from_file(vid_file, video_url, existing_thumbs, need)
    except Exception:
        return []


def _fetch_channel_top_videos(
    url: str,
    platform: str,
    existing_thumbs: set[str],
    need: int,
    video_urls: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Extract up to `need` images from discovered videos/posts, falling back to channel HTML."""
    if not url or not url.startswith("http") or need <= 0:
        return []
    found: List[Dict[str, Any]] = []
    seen = {_thumb_dedupe_key(t) for t in existing_thumbs if _is_renderable_thumb(t)}
    is_yt = platform == "youtube" or "youtube.com" in url
    channel_norm = url.rstrip("/")

    for v_url in (video_urls or []):
        if len(found) >= need:
            break
        if v_url.rstrip("/") == channel_norm:
            continue
        found.extend(_extract_video_frame_takes(v_url, seen, need - len(found)))

    if len(found) < need and (platform in ("tiktok", "facebook") or "tiktok.com" in url or "facebook.com" in url):
        found.extend(_extract_reel_takes_via_glasser(url, platform, seen, need - len(found)))

    if len(found) < need and not is_yt:
        for v_url in (video_urls or []):
            if len(found) >= need:
                break
            if not any(seg in v_url for seg in ("/posts/", "/photos/")):
                continue
            try:
                req = urllib.request.Request(v_url, headers={"User-Agent": "facebookexternalhit/1.1"})
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    html = resp.read(65_536).decode("utf-8", errors="ignore")
                found.extend(
                    enrichment.parse_top_videos_from_html(
                        "",
                        html,
                        v_url,
                        seen,
                        need - len(found),
                        thumb_dedupe_fn=_thumb_dedupe_key,
                        thumb_renderable_fn=_is_renderable_thumb,
                        inline_thumb_fn=_inline_thumb_url,
                    )
                )
            except Exception:
                pass

    if len(found) < need:
        target_url = channel_norm
        if is_yt and not target_url.endswith(("/videos", "/shorts")):
            target_url = f"{target_url}/videos"
        try:
            req = urllib.request.Request(target_url, headers=enrichment.channel_fetch_headers(url, "youtube" if is_yt else ""))
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                raw = resp.read(262_144)
            html = raw.decode("utf-8", errors="ignore")
            found.extend(
                enrichment.parse_top_videos_from_html(
                    "youtube" if is_yt else "",
                    html,
                    url,
                    seen,
                    need - len(found),
                    thumb_dedupe_fn=_thumb_dedupe_key,
                    thumb_renderable_fn=_is_renderable_thumb,
                    inline_thumb_fn=_inline_thumb_url,
                )
            )
        except Exception:
            pass
    return found[:need]


def _merge_top_videos(
    primary: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge video dicts, keeping up to 3 with distinct renderable thumbnail_url first."""
    with_thumb: List[Dict[str, Any]] = []
    without_thumb: List[Dict[str, Any]] = []
    seen_thumbs: set[str] = set()
    for v in [*primary, *extra]:
        if not isinstance(v, dict):
            continue
        thumb = str(v.get("thumbnail_url") or "").strip()
        if _is_renderable_thumb(thumb):
            key = _thumb_dedupe_key(thumb)
            if key not in seen_thumbs:
                seen_thumbs.add(key)
                with_thumb.append(v)
        else:
            without_thumb.append(v)
    return (with_thumb + without_thumb)[:3]


def _enrich_creator_top_videos(creators: List[Dict[str, Any]]) -> None:
    """Ensure each creator has up to 3 top_videos with thumbnail_url, using Postgres cache first."""
    urls = [str(c.get("url") or "") for c in creators if str(c.get("url") or "").startswith("http")]
    cached_map = cache.read_cached_creator_top_videos(urls)

    needing: List[Tuple[Dict[str, Any], set[str], int]] = []
    cache_writes: List[Tuple[str, List[Dict[str, Any]]]] = []
    for c in creators:
        url = str(c.get("url") or "")
        cur = [v for v in (c.get("top_videos") or []) if isinstance(v, dict)]
        cached_vids = cached_map.get(url) or []
        if cached_vids:
            cur = _merge_top_videos(cur, cached_vids)
        for v in cur:
            t = str(v.get("thumbnail_url") or "").strip()
            if "lookaside.fbsbx.com" in t or "-sign.tiktokcdn" in t or ".fbcdn.net" in t or "i.ytimg.com/vi/" in t:
                v["thumbnail_url"] = _inline_thumb_url(t)
        cur = _merge_top_videos(cur, [])
        c["top_videos"] = cur
        existing_thumbs = {
            str(v.get("thumbnail_url") or "").strip()
            for v in cur
            if _is_renderable_thumb(str(v.get("thumbnail_url") or ""))
        }
        need = 3 - len(existing_thumbs)
        if need > 0 and url.startswith("http"):
            needing.append((c, existing_thumbs, need))
        elif existing_thumbs and len(existing_thumbs) > len(cached_vids) and url.startswith("http"):
            cache_writes.append((url, [v for v in cur if _is_renderable_thumb(str(v.get("thumbnail_url") or ""))][:3]))

    if needing:
        with ThreadPoolExecutor(max_workers=min(5, len(needing))) as pool:
            results = pool.map(
                lambda item: _fetch_channel_top_videos(
                    item[0]["url"],
                    str(item[0].get("platform") or ""),
                    item[1],
                    item[2],
                    video_urls=[str(v.get("url") or "") for v in (item[0].get("top_videos") or []) if isinstance(v, dict) and v.get("url")],
                ),
                needing,
            )
            for (c, _, _), extra in zip(needing, results):
                url = str(c.get("url") or "")
                if extra:
                    cur = [v for v in (c.get("top_videos") or []) if isinstance(v, dict)]
                    c["top_videos"] = _merge_top_videos(cur, extra)
                with_thumb = [v for v in (c.get("top_videos") or []) if isinstance(v, dict) and _is_renderable_thumb(str(v.get("thumbnail_url") or ""))]
                if with_thumb and len(with_thumb) > len(cached_map.get(url) or []):
                    cache_writes.append((url, with_thumb[:3]))

    if cache_writes:
        cache.write_cached_creator_top_videos(cache_writes)


def _run_agent_prompt(
    prompt: str,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    cwd: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    timeout_sec: float = 30.0,
    mode: Optional[str] = None,
) -> Optional[str]:
    """Run a single agent prompt via `ctx.agent_runner` or `loop.agent` (`acp` or `cloud`)."""
    if ctx is not None and ctx.agent_runner is not None:
        return ctx.agent_runner(prompt)
    resolved_mode = resolve_effective_agent_mode(mode, agent_id)
    if resolved_mode is None or (resolved_mode == "acp" and not agent_id):
        return None
    return run_agent_prompt(
        prompt,
        mode=resolved_mode,
        agent_id=agent_id,
        model=None if resolved_mode == "cloud" else model,
        cwd=cwd,
        log=log,
        timeout_sec=timeout_sec,
    )


def expand_keyword(
    keyword: str,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    cwd: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    language: Optional[str] = None,
    count: int = 3,
) -> List[Dict[str, str]]:
    """Expand keyword into [original] + up to `count` same-language anchor-preserving terms."""
    kw = re.sub(r"\s+", " ", (keyword or "")).strip()
    if not kw:
        return []
    _log = log or (lambda _msg: None)
    queries: List[Dict[str, str]] = [{"kind": "original", "text": kw}]

    known = config.FALLBACK_EXPANSIONS.get(kw.lower())
    if known:
        abbr, vi = known
        return config.dedup_queries([
            {"kind": "original", "text": kw},
            {"kind": "abbreviation", "text": abbr},
            {"kind": "vi", "text": vi},
        ])

    has_vi = bool(re.search(r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", kw, re.I))
    lang = language or ("vi" if has_vi else "en")
    prompt = prompt_lib.build_expand_keyword_prompt(kw, language=lang, count=count)

    anchor = ""
    try:
        raw = _run_agent_prompt(prompt, agent_id=agent_id, model=model, cwd=cwd, log=_log, ctx=ctx, timeout_sec=90.0)
        parsed = _parse_json_object(raw)
        if parsed:
            anchor = str(parsed.get("anchor") or parsed.get("focus") or "").strip()
            for item in parsed.get("keywords") or []:
                text = str(item or "").strip()
                if text:
                    queries.append({"kind": "expanded", "text": text})
            for legacy_key in ("abbreviation", "vi"):
                if parsed.get(legacy_key):
                    queries.append({"kind": legacy_key, "text": str(parsed[legacy_key])})
    except Exception as exc:
        _log(f"Bỏ qua mở rộng từ khoá qua agent ({exc}); dùng từ khoá gốc.")

    deduped = config.dedup_queries(queries, limit=1 + max(0, count))
    if anchor and deduped:
        deduped[0]["anchor"] = anchor
    return deduped


_CREATOR_SCORE_CRITERIA = [
    "Off-topic: creator content and titles are unrelated to the search keyword.",
    "Tangential: loosely connected niche or only occasional overlap with the keyword.",
    "Adjacent: closely related niche or complementary audience for the keyword.",
    "Direct: creator's main niche and video titles directly match the search keyword.",
]
_LABEL_TO_SCORE = {"direct": 90, "adjacent": 65, "tangential": 35, "off_topic": 10}


def _score_to_relevance(score: int) -> str:
    if score >= 75:
        return "direct"
    if score >= 45:
        return "adjacent"
    if score >= 20:
        return "tangential"
    return "off_topic"


def analyze_creator_relevance(
    keyword: str,
    creators: List[Dict[str, Any]],
    reels: List[Dict[str, Any]],
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    cwd: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    timeout_sec: float = 240.0,
    language: Optional[str] = None,
    batch_size: int = 5,
    on_batch: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> None:
    """Score each creator's relevance (0-100) to keyword via Jev in batches; mutates creators in place."""
    if not creators:
        return
    _log = log or (lambda _msg: None)
    titles_by_url: Dict[str, List[str]] = {}
    for r in reels:
        u = (r.get("author_url") or "").strip()
        title = re.sub(r"\s+", " ", (r.get("title") or "")).strip()[:160]
        if u and title:
            titles_by_url.setdefault(u, []).append(title)

    cached_rel = cache.read_cached_creator_relevance(keyword, [str(c.get("url") or "") for c in creators if c.get("url")])
    analyzed: List[Dict[str, Any]] = []
    uncached: List[Dict[str, Any]] = []
    for c in creators:
        hit = cached_rel.get(str(c.get("url") or ""))
        if hit and hit.get("relevance_score") is not None:
            c["relevance"] = hit.get("relevance", "")
            c["relevance_score"] = int(hit["relevance_score"])
            analyzed.append(c)
        else:
            uncached.append(c)

    if analyzed and on_batch is not None:
        try:
            on_batch(list(analyzed))
        except Exception:
            pass

    if not uncached:
        return

    step = max(1, int(batch_size or 5))
    batches = [uncached[start : start + step] for start in range(0, len(uncached), step)]

    def _run_one_batch(batch: List[Dict[str, Any]]) -> List[Tuple[str, str, str, int]]:
        items = [
            {
                "key": c["url"],
                "name": c.get("name") or c.get("handle") or "",
                "platform": c.get("platform") or "",
                "followers": c.get("followers") or 0,
                "titles": titles_by_url.get(c["url"], [])[:3],
            }
            for c in batch
        ]
        rel_writes: List[Tuple[str, str, str, int]] = []
        try:
            if ctx is not None and ctx.agent_runner is not None:
                prompt = prompt_lib.build_creator_relevance_prompt(keyword, items, language=language)
                raw = _run_agent_prompt(
                    prompt, agent_id=agent_id, model=model, cwd=cwd, log=_log, ctx=ctx, timeout_sec=timeout_sec
                )
                parsed = _parse_json_object(raw) or {}
                for c in batch:
                    entry = parsed.get(c["url"]) or parsed.get(c.get("handle", ""))
                    if isinstance(entry, dict):
                        rel = str(entry.get("relevance") or "").strip()
                        raw_sc = entry.get("relevance_score")
                        sc = max(0, min(100, int(raw_sc))) if raw_sc is not None else _LABEL_TO_SCORE.get(rel.lower(), 0)
                        c["relevance"] = rel or _score_to_relevance(sc)
                        c["relevance_score"] = sc
                        if c.get("url") and c["relevance"]:
                            rel_writes.append((c["url"], c["relevance"], "", sc))
            else:
                questions = {
                    c["url"]: {
                        "type": "score",
                        "instructions": (
                            f"How relevant is creator `{c['url']}` in `creators` (name, platform, followers, recent video titles) "
                            "to `keyword`?"
                        ),
                        "criteria": _CREATOR_SCORE_CRITERIA,
                    }
                    for c in batch
                    if c.get("url")
                }
                answers = decisions.system_one(
                    {"keyword": keyword, "creators": items},
                    questions,
                    timeout=min(timeout_sec, 90.0),
                )
                for c in batch:
                    ans = answers.get(c.get("url", ""))
                    if isinstance(ans, dict):
                        sc = max(0, min(100, round(float(ans.get("score", 0.0)) / 3.0 * 100)))
                        c["relevance_score"] = sc
                        c["relevance"] = _score_to_relevance(sc)
                        if c.get("url"):
                            rel_writes.append((c["url"], c["relevance"], "", sc))
        except Exception as exc:
            _log(f"Bỏ qua phân tích độ liên quan qua agent ({exc}).")
        if rel_writes:
            cache.write_cached_creator_relevance(keyword, rel_writes)
        return rel_writes

    workers = 1 if resolve_effective_agent_mode(None, agent_id) == "acp" else min(5, len(batches))
    if workers <= 1:
        for batch in batches:
            _run_one_batch(batch)
            analyzed.extend(batch)
            if on_batch is not None:
                try:
                    on_batch(list(analyzed))
                except Exception:
                    pass
    else:
        with ThreadPoolExecutor(max_workers=workers) as apool:
            futs = [runtime.submit_with_context(apool, _run_one_batch, b) for b in batches]
            for batch, fut in zip(batches, futs):
                fut.result()
                analyzed.extend(batch)
                if on_batch is not None:
                    try:
                        on_batch(list(analyzed))
                    except Exception:
                        pass


def _glasser_run_json(
    provider: str,
    endpoint: str,
    version: int,
    payload: Dict[str, Any],
    cache_dir: Optional[Path],
    task_id: Optional[str] = None,
    timeout: float = 45.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[Optional[Any], Optional[str], Optional[Exception]]:
    """Run a single Glasser endpoint via the shared single-flight, semaphore-bounded runner."""
    return glasser.run_glasser_json(
        provider=provider,
        endpoint=endpoint,
        version=version,
        payload=payload,
        cache_dir=cache_dir,
        task_id=task_id,
        timeout=timeout,
        sub_action="keyword_search",
        cache_sub_action="keyword_cache",
        ctx=ctx,
    )


_OEMBED_CACHE = normalize._OEMBED_CACHE
_infer_serper_author = normalize._infer_serper_author
_resolve_serper_redirects = normalize._resolve_serper_redirects
_normalize_search_result = normalize.normalize_search_result


def search_platform(
    platform: str,
    query: str,
    cache_dir: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    include_pages: bool = True,
    time_range: Optional[str] = None,
    region: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Search a single platform for a query via PlatformSpec + Glasser."""
    spec = platforms.get_platform(platform)
    if spec is None or spec.search_queries_fn is None:
        return [], None
    query_specs = spec.search_queries_fn(query)
    if not query_specs:
        return [], None

    run_json = glasser_fn or _glasser_run_json

    def _call(provider: str, endpoint: str, version: int, payload: Dict[str, Any]):
        if run_json is _glasser_run_json and ctx is not None:
            return run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id, ctx=ctx)
        return run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id)

    videos: List[Dict[str, Any]] = []
    seen_urls = set()
    src: Optional[str] = None
    err: Optional[Exception] = None

    for idx, (provider, endpoint, version, payload, parser_kind) in enumerate(query_specs):
        if idx > 0 and not include_pages and (videos or err is not None):
            break
        req_payload = dict(payload)
        if platform == "tiktok" and endpoint == "/v1/tiktok/search/keyword":
            if time_range:
                req_payload["date_posted"] = TIME_RANGE_TIKTOK_SEARCH[normalize_time_range(time_range)]
            if region:
                req_payload["region"] = region
        q_data, q_src, q_err = _call(provider, endpoint, version, req_payload)
        if q_data is not None:
            for item in _normalize_search_result(parser_kind, q_data, query, platform):
                u = (item.get("url") or "").strip()
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    videos.append(item)
            if q_src == "glasser_api" or src is None:
                src = q_src
        if q_err is not None:
            err = q_err

    if err is not None and not videos:
        if aggregator is not None:
            aggregator.add(handle_glasser_error(err, log=log))
        elif log:
            log(f"[{platform}] {err}")
    return videos, src


_VIDEO_RELEVANCE_CRITERIA = [
    "Completely irrelevant to `keyword` (spam, prank, kids content, unrelated product/skit/meme, or misleading hashtag stuffing).",
    "Weakly or tangentially related to `keyword` (generic unrelated fashion/beauty/lifestyle or wrong niche with no clear tie to `keyword`).",
    "Clearly related to `keyword` (same topic/niche/intent in title/caption or creator/channel identity).",
    "Direct, unmistakable match to `keyword` in title/caption and/or creator/channel name.",
]


def filter_videos_by_relevance(
    keyword: str,
    videos: List[Dict[str, Any]],
    *,
    log: Optional[Callable[[str], None]] = None,
    batch_size: int = 20,
    min_score: float = 1.5,
    timeout_sec: float = 90.0,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Score video relevance (0-3) via Gemini Decisions model and drop irrelevant items.

    Returns (kept_videos, dropped_videos). Fails open per batch if API key is missing or call fails.
    """
    if not videos or not (keyword or "").strip():
        return list(videos), []
    _log = log or (lambda _msg: None)
    api_key = decisions.load_gemini_api_key()
    if not api_key:
        _log("Bỏ qua lọc độ liên quan video (chưa cấu hình GEMINI_API_KEY).")
        return list(videos), []

    step = max(1, int(batch_size or 20))
    batches = [videos[i : i + step] for i in range(0, len(videos), step)]

    def _score_batch(batch: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        items = [
            {
                "id": str(idx),
                "platform": str(v.get("platform") or ""),
                "title": re.sub(r"\s+", " ", str(v.get("title") or "")).strip()[:240],
                "creator": str(v.get("author_name") or v.get("author_handle") or "").strip()[:100],
                "handle": str(v.get("author_handle") or "").strip()[:80],
            }
            for idx, v in enumerate(batch)
        ]
        questions = {
            str(idx): {
                "type": "score",
                "instructions": (
                    f"How relevant is video id `{idx}` (its title/caption and creator/handle) in `videos` "
                    "to `keyword`? Judge strictly on actual content/creator meaning, ignoring stuffed hashtags."
                ),
                "criteria": _VIDEO_RELEVANCE_CRITERIA,
            }
            for idx in range(len(batch))
        }
        try:
            answers = decisions.system_one(
                {"keyword": keyword, "videos": items},
                questions,
                timeout=timeout_sec,
                api_key=api_key,
            )
        except Exception as exc:
            _log(f"Bỏ qua lọc độ liên quan batch ({exc}).")
            return list(batch), []

        kept: List[Dict[str, Any]] = []
        dropped: List[Dict[str, Any]] = []
        for idx, v in enumerate(batch):
            ans = answers.get(str(idx))
            if not isinstance(ans, dict) or ans.get("score") is None:
                kept.append(v)
                continue
            raw_score = float(ans.get("score", 0.0))
            v_copy = dict(v)
            v_copy["relevance_score"] = max(0, min(100, round(raw_score / 3.0 * 100)))
            if raw_score >= min_score:
                kept.append(v_copy)
            else:
                dropped.append(v_copy)
        return kept, dropped

    kept_all: List[Dict[str, Any]] = []
    dropped_all: List[Dict[str, Any]] = []
    workers = min(5, len(batches))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for kept_b, dropped_b in pool.map(_score_batch, batches):
            kept_all.extend(kept_b)
            dropped_all.extend(dropped_b)
    _log(f"Lọc độ liên quan video '{keyword}': giữ {len(kept_all)}, loại {len(dropped_all)} (min_score={min_score}).")
    return kept_all, dropped_all
