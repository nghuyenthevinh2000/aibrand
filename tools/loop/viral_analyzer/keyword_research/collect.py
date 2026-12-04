"""Collection helpers for cross-platform keyword search and follower enrichment."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse
import urllib.request

from tools.loop.agent import decisions
from tools.loop.agent.agent import resolve_effective_agent_mode, run_agent_prompt
from backend.errors import ErrorAggregator, handle_glasser_error
from tools.loop.viral_analyzer import cache, glasser, normalize, platforms, runtime
from tools.loop.viral_analyzer.keyword_research import config
from tools.loop.viral_analyzer.keyword_research import prompt as prompt_lib


def _channel_fetch_headers(url: str, is_yt: bool) -> Dict[str, str]:
    if is_yt:
        ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    elif "tiktok.com" in url:
        ua = "facebookexternalhit/1.1"
    else:
        ua = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
    return {"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"}


def _parse_followers_from_html(html: str, is_yt: bool) -> int:
    if is_yt:
        m_yt = re.search(
            r'"metadataParts":\[\{"text":\{"content":"([0-9]+(?:[.,][0-9]+)*\s*[KMB]?)\s+subscribers"',
            html,
            re.IGNORECASE,
        )
        if m_yt:
            count = normalize.parse_compact_count(m_yt.group(1))
            if count > 0:
                return count
    m_json = re.search(r'"followerCount"\s*:\s*(\d+)', html)
    if m_json:
        return int(m_json.group(1))
    m = re.search(
        r'([0-9]+(?:[.,][0-9]+)*\s*(?:TR|[KMBN])?)\s+(?:subscribers|Followers|followers|người theo dõi|lượt thích|members|thành viên)',
        html,
        re.IGNORECASE,
    )
    return normalize.parse_compact_count(m.group(1)) if m else 0


def _parse_top_videos_from_html(
    html: str,
    url: str,
    is_yt: bool,
    existing_thumbs: set[str],
    need: int,
) -> List[Dict[str, Any]]:
    if need <= 0 or not html:
        return []
    found: List[Dict[str, Any]] = []
    seen = set(existing_thumbs)
    if is_yt:
        for vid in re.findall(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', html):
            thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            if thumb in seen:
                continue
            seen.add(thumb)
            found.append({
                "title": "",
                "url": f"https://www.youtube.com/watch?v={vid}",
                "thumbnail_url": thumb,
                "views": 0,
            })
            if len(found) >= need:
                return found
    else:
        patterns = (
            r'"(?:cover|originCover|dynamicCover|thumbnail_url|display_url)"\s*:\s*"(https?:[^"]+)"',
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](https?://[^"\']+)["\']',
        )
        for pat in patterns:
            for raw_u in re.findall(pat, html):
                thumb = raw_u.replace("\\u002F", "/").replace("\\u0026", "&").replace("\\/", "/").strip()
                if not thumb.startswith(("http://", "https://")) or thumb in seen:
                    continue
                seen.add(thumb)
                found.append({"title": "", "url": url, "thumbnail_url": thumb, "views": 0})
                if len(found) >= need:
                    return found
    return found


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
    target_url = url.rstrip("/")
    if is_yt and need_videos > 0 and not target_url.endswith(("/videos", "/shorts")):
        target_url = f"{target_url}/videos"
    headers = _channel_fetch_headers(url, is_yt)
    read_limit = 262_144 if (is_yt or need_videos > 0) else 32_768
    html = ""
    count = 0
    for attempt in range(2):
        try:
            req = urllib.request.Request(target_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read() if is_yt and need_videos == 0 else resp.read(read_limit)
            html = raw.decode("utf-8", errors="ignore")
            count = _parse_followers_from_html(html, is_yt)
            if count > 0 or need_videos > 0:
                break
        except Exception:
            pass
        if attempt == 0:
            time.sleep(0.3)
    videos = _parse_top_videos_from_html(html, url, is_yt, existing_thumbs, need_videos) if html else []
    return count, videos


def _fetch_public_followers(url: str, timeout: float = 4.0, use_db_cache: bool = True) -> int:
    """Fetch public follower/subscriber count from channel HTML (<head> 32KB for FB/IG/TT)."""
    if not url or not url.startswith("http"):
        return 0
    if use_db_cache:
        cached = cache.read_cached_followers([url])
        if cached.get(url):
            return cached[url]
    count, _ = _fetch_channel_public_info(url, "", set(), 0, timeout=timeout)
    if use_db_cache and count > 0:
        cache.write_cached_followers([(url, count)])
    return count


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


def _extract_video_frame_takes(
    video_url: str,
    existing_thumbs: set[str],
    need: int,
    timeout: float = 8.0,
) -> List[Dict[str, Any]]:
    """Extract up to `need` image takes from a discovered video URL (YouTube frames or yt-dlp+ffmpeg)."""
    if not video_url or not video_url.startswith("http") or need <= 0:
        return []
    vid = _youtube_video_id(video_url)
    if vid:
        found: List[Dict[str, Any]] = []
        for idx in (1, 2, 3):
            thumb = f"https://i.ytimg.com/vi/{vid}/{idx}.jpg"
            if thumb in existing_thumbs:
                continue
            existing_thumbs.add(thumb)
            found.append({"title": "", "url": video_url, "thumbnail_url": thumb, "views": 0})
            if len(found) >= need:
                break
        return found

    yt_dlp = shutil.which("yt-dlp")
    ffmpeg = shutil.which("ffmpeg")
    if not yt_dlp or not ffmpeg:
        return []
    try:
        res = subprocess.run(
            [yt_dlp, "-g", "--no-warnings", "--no-playlist", "-f", "mp4/best", video_url],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        stream_url = next((ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith("http")), "")
        if not stream_url:
            return []
        found = []
        for sec in (1, 3, 6):
            if len(found) >= need:
                break
            ff = subprocess.run(
                [
                    ffmpeg, "-y", "-ss", str(sec), "-i", stream_url,
                    "-frames:v", "1", "-vf", "scale=320:-1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
                ],
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            if ff.returncode == 0 and ff.stdout:
                data_uri = f"data:image/jpeg;base64,{base64.b64encode(ff.stdout).decode('ascii')}"
                if data_uri not in existing_thumbs:
                    existing_thumbs.add(data_uri)
                    found.append({"title": "", "url": video_url, "thumbnail_url": data_uri, "views": 0})
        return found
    except Exception:
        return []


def _fetch_channel_top_videos(
    url: str,
    platform: str,
    existing_thumbs: set[str],
    need: int,
    video_urls: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Extract up to `need` images from the creator's discovered videos first, falling back to channel HTML."""
    if not url or not url.startswith("http") or need <= 0:
        return []
    found: List[Dict[str, Any]] = []
    seen = set(existing_thumbs)
    if video_urls:
        for v_url in video_urls:
            if len(found) >= need:
                break
            takes = _extract_video_frame_takes(v_url, seen, need - len(found))
            found.extend(takes)

    if len(found) < need:
        is_yt = platform == "youtube" or "youtube.com" in url
        target_url = url.rstrip("/")
        if is_yt and not target_url.endswith(("/videos", "/shorts")):
            target_url = f"{target_url}/videos"
        try:
            req = urllib.request.Request(target_url, headers=_channel_fetch_headers(url, is_yt))
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                raw = resp.read(262_144)
            html = raw.decode("utf-8", errors="ignore")
            found.extend(_parse_top_videos_from_html(html, url, is_yt, seen, need - len(found)))
        except Exception:
            pass
    return found[:need]


def _merge_top_videos(
    primary: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Merge video dicts, keeping up to 3 with distinct non-empty thumbnail_url first."""
    with_thumb: List[Dict[str, Any]] = []
    without_thumb: List[Dict[str, Any]] = []
    seen_thumbs: set[str] = set()
    for v in [*primary, *extra]:
        if not isinstance(v, dict):
            continue
        thumb = str(v.get("thumbnail_url") or "").strip()
        if thumb:
            if thumb not in seen_thumbs:
                seen_thumbs.add(thumb)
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
            c["top_videos"] = cur
        existing_thumbs = {str(v.get("thumbnail_url") or "").strip() for v in cur if v.get("thumbnail_url")}
        need = 3 - len(existing_thumbs)
        if need > 0 and url.startswith("http"):
            needing.append((c, existing_thumbs, need))
        elif existing_thumbs and len(existing_thumbs) > len(cached_vids) and url.startswith("http"):
            cache_writes.append((url, [v for v in cur if v.get("thumbnail_url")][:3]))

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
                with_thumb = [v for v in (c.get("top_videos") or []) if isinstance(v, dict) and v.get("thumbnail_url")]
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
    """Run a single agent prompt via `ctx.agent_runner` or `tools.loop.agent` (`acp` or `cloud`)."""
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


def _parse_json_object(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    match = re.search(r"\{[\s\S]*\}", raw or "")
    if not match:
        return None
    parsed = json.loads(match.group(0))
    return parsed if isinstance(parsed, dict) else None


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


_OEMBED_CACHE: Dict[str, Tuple[str, str]] = {}


def _infer_serper_author(url: str, real_platform: str, fallback_name: str) -> Tuple[str, str]:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if real_platform == "tiktok" and parts and parts[0].startswith("@"):
        return platforms.social_handle(url)
    if real_platform == "facebook" and parts:
        if parts[0] == "groups" and len(parts) >= 2:
            return fallback_name or f"group_{parts[1]}", f"https://www.facebook.com/groups/{parts[1]}"
        if parts[0] in {"permalink.php", "story.php"}:
            page_id = (parse_qs(parsed.query).get("id") or [""])[0]
            if page_id:
                return fallback_name or f"profile_{page_id}", f"https://www.facebook.com/profile.php?id={page_id}"
        if parts[0] not in {
            "reel", "reels", "watch", "share", "groups", "ads", "events", "permalink.php", "story.php", "video.php",
        }:
            return platforms.social_handle(url)
    if real_platform == "instagram" and parts and parts[0] not in {"reel", "reels", "p", "tv", "stories"}:
        return platforms.social_handle(url)
    if real_platform == "youtube":
        if parts and (parts[0].startswith("@") or parts[0] in {"channel", "c", "user"}):
            return platforms.social_handle(url)
        cached = _OEMBED_CACHE.get(url)
        if cached is not None:
            return cached if cached[1] else (fallback_name, "")
        with runtime.SINGLE_FLIGHT.acquire(f"oembed:{url}"):
            cached = _OEMBED_CACHE.get(url)
            if cached is not None:
                return cached if cached[1] else (fallback_name, "")
            resolved: Tuple[str, str] = ("", "")
            try:
                oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe=':/?=&')}&format=json"
                with urllib.request.urlopen(oembed_url, timeout=3.0) as resp:
                    au = str(json.loads(resp.read().decode("utf-8")).get("author_url") or "")
                    if au:
                        resolved = platforms.social_handle(au)
            except Exception:
                pass
            if len(_OEMBED_CACHE) > 1024:
                _OEMBED_CACHE.clear()
            _OEMBED_CACHE[url] = resolved
            return resolved if resolved[1] else (fallback_name, "")
    return fallback_name, ""


def _resolve_serper_redirects(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    items_key = "videos" if isinstance(data.get("videos"), list) else ("organic" if isinstance(data.get("organic"), list) else None)
    if not items_key:
        return data
    items = data[items_key]
    goto_indices = [
        i for i, item in enumerate(items)
        if isinstance(item, dict) and "google.com/goto" in str(item.get("link") or item.get("url") or "")
    ]
    if not goto_indices:
        return data
    new_items = [dict(item) if isinstance(item, dict) else item for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(goto_indices))) as pool:
        resolved = list(pool.map(
            lambda idx: platforms.resolve_short_url(str(new_items[idx].get("link") or new_items[idx].get("url") or "")),
            goto_indices,
        ))
    for idx, target in zip(goto_indices, resolved):
        if target and target != (new_items[idx].get("link") or new_items[idx].get("url")):
            new_items[idx]["link"] = target
    return {**data, items_key: new_items}


def _normalize_search_result(parser_kind: str, data: Any, query: str, platform: str) -> List[Dict[str, Any]]:
    if data is None:
        return []
    if parser_kind == "youtube":
        return normalize.normalize_search_youtube(data, query)
    if parser_kind in ("google", "facebook_serper"):
        return normalize.normalize_search_serper(
            _resolve_serper_redirects(data),
            query,
            platform,
            detect_platform_fn=platforms.detect_platform,
            infer_author_fn=_infer_serper_author,
        )
    if parser_kind == "facebook_ads":
        return normalize.normalize_search_fb_ads(data, query)
    if parser_kind == "tiktok":
        return normalize.normalize_search_tiktok(data, query)
    if parser_kind == "instagram":
        return normalize.normalize_search_instagram(data, query)
    spec = platforms.get_platform(platform)
    if spec is not None and spec.normalize_search_fn is not None:
        return spec.normalize_search_fn(data, query)
    return []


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
        q_data, q_src, q_err = _call(provider, endpoint, version, payload)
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
