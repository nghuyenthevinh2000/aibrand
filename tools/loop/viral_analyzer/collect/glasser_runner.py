"""Shared Glasser API runners for profile reels, keyword search, and transcripts."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loop.errors import ErrorAggregator, handle_glasser_error
from loop.viral_analyzer import glasser, runtime
from loop.viral_analyzer.collect import normalize, platforms

logger = logging.getLogger(__name__)


def unwrap_output(data: Any) -> Dict[str, Any]:
    """Unwrap Glasser `--json` envelope or return raw provider dict."""
    if isinstance(data, dict) and isinstance(data.get("output"), dict) and "provider" in data:
        return data["output"]
    return data if isinstance(data, dict) else {}


def _resolve_profile_query(
    target: Dict[str, Any],
    config: Any,
) -> Tuple[str, str, str, str, str, int, Dict[str, Any]]:
    raw_url = str(target.get("url") or "").strip()
    detected = platforms.detect_platform(raw_url) if raw_url else ""
    platform = str(target.get("platform") or detected or "facebook").strip().lower()
    spec = platforms.get_platform(platform)
    if spec is None or spec.profile_query_fn is None:
        platform = "facebook"
        spec = platforms.get_platform("facebook")

    handle = str(target.get("handle") or "").strip()
    canonical_url = raw_url
    if not handle or handle == "unknown":
        if raw_url:
            try:
                h, canonical = platforms.social_handle(raw_url)
                handle = h or "unknown"
                canonical_url = canonical or raw_url
            except Exception:
                handle = "unknown"
        else:
            handle = "unknown"

    profile_url = canonical_url or raw_url or platforms.default_profile_url(platform, handle)
    assert spec is not None and spec.profile_query_fn is not None
    provider, endpoint, endpoint_version, query_payload = spec.profile_query_fn(handle, profile_url, config)
    return platform, handle, profile_url, provider, endpoint, endpoint_version, query_payload


def _normalize_profile_reels(data: Any, platform: str, handle: str) -> List[Dict[str, Any]]:
    spec = platforms.get_platform(platform)
    if spec is not None and spec.normalize_profile_fn is not None:
        return spec.normalize_profile_fn(data, handle)
    return []


def resolve_profile_cache_keys(target: Dict[str, Any], config: Any) -> Tuple[str, str, str, str, str]:
    """Return (platform, handle, cache_key, provider, endpoint) for a profile/channel target."""
    platform, handle, _profile_url, provider, endpoint, _ver, _payload = _resolve_profile_query(target, config)
    cache_key = handle if platform == "facebook" else f"{platform}:{handle}"
    return platform, handle, cache_key, provider, endpoint


def fetch_target_reels(
    target: Dict[str, Any],
    config: Any,
    cache_dir: Optional[Path] = None,
    legacy_cache: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    error_collector: Optional[List[glasser.GlasserError]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    prefetched_cache: Optional[Dict[str, Tuple[List[Dict[str, Any]], str, str]]] = None,
    pending_cache_writes: Optional[List[Tuple[str, List[Dict[str, Any]], str, str, Optional[float]]]] = None,
    not_found_collector: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Fetch profile/channel reels or videos via single-flight Glasser ScrapeCreators or cache."""
    # Look up cache helpers via the collect package so tests patching
    # loop.viral_analyzer.collect.read_cached_reels / write_cached_reels apply.
    from loop.viral_analyzer import collect as _collect_pkg

    read_cached = _collect_pkg.read_cached_reels
    write_cached = _collect_pkg.write_cached_reels

    eng_ctx = ctx or runtime.default_context()
    platform, handle, profile_url, provider, endpoint, endpoint_version, query_payload = _resolve_profile_query(
        target, config
    )
    cache_key = handle if platform == "facebook" else f"{platform}:{handle}"
    slug = cache_key.replace(":", "_").replace(".", "_")

    with eng_ctx.single_flight.acquire(f"profile:{cache_key}"):
        cached = None
        if prefetched_cache is not None:
            cached = prefetched_cache.get(cache_key)
            if cached is None and cache_key != handle:
                cached = prefetched_cache.get(handle)
        if cached is None and (prefetched_cache is None or legacy_cache):
            cached = read_cached(
                cache_key,
                cache_dir=cache_dir,
                legacy_cache=legacy_cache,
                allow_expired=False,
            )
            if cached is None and cache_key != handle:
                cached = read_cached(
                    handle,
                    cache_dir=cache_dir,
                    legacy_cache=legacy_cache,
                    allow_expired=False,
                )
        if cached is not None:
            reels, _status, src_label = cached
            if _status == "not_found" and not_found_collector is not None:
                not_found_collector.append(handle)
            runtime.record_cost_event(
                provider=provider,
                endpoint=endpoint,
                cost_micro=0,
                cache_hit=True,
                sub_action="profile_cache",
            )
            msg = f"    [cache] Dùng cache ({len(reels)} reel) cho {handle} ({src_label})."
            print(msg)
            if progress_cb:
                progress_cb(f"[cache] Dùng cache ({len(reels)} reel) cho {handle} ({src_label})")
            return reels

        msg = f"    [api] Gọi Glasser ({platform}) cho {handle}..."
        print(msg)
        if progress_cb:
            progress_cb(f"[api] Gọi Glasser ({platform}) cho {handle}...")

        temp_out = runtime.unique_temp_path(f"glasser_{slug}", ".json")
        idempotency_key = f"viral-loop-{slug}-{int(time.time() // 86400)}"

        ok, _err_msg, glasser_err = glasser.execute_glasser_query(
            profile_url=profile_url,
            provider=provider,
            endpoint=endpoint,
            endpoint_version=endpoint_version,
            idempotency_key=idempotency_key,
            temp_out=temp_out,
            handle=handle,
            timeout=45.0,
            payload=query_payload,
            ctx=eng_ctx,
        )

        if ok and temp_out.exists():
            try:
                with open(temp_out, "r", encoding="utf-8") as f:
                    data = json.load(f)
                reels = _normalize_profile_reels(data, platform, handle)
                status = data.get("status", "ok") if isinstance(data, dict) else "ok"
                if pending_cache_writes is not None:
                    pending_cache_writes.append((cache_key, reels, status, profile_url, time.time()))
                else:
                    write_cached(
                        handle=cache_key,
                        reels=reels,
                        status=status,
                        profile_url=profile_url,
                    )
                for r in reels:
                    if isinstance(r, dict):
                        r["_source"] = "glasser"
                if status == "not_found":
                    if not_found_collector is not None:
                        not_found_collector.append(handle)
                    status_msg = f"    [api] Kênh {handle} không tồn tại hoặc không có reels (not_found)."
                    print(status_msg)
                    if progress_cb:
                        progress_cb(f"[api] Kênh {handle} không tồn tại hoặc không có reels (not_found)")
                else:
                    success_msg = f"    [api] Glasser thành công ({len(reels)} reel) cho {handle}."
                    print(success_msg)
                    if progress_cb:
                        progress_cb(f"[api] Glasser thành công ({len(reels)} reel mới từ API) cho {handle}")
                return reels
            except Exception as read_err:
                glasser_err = glasser.GlasserExecutionError(
                    message=f"Không đọc được file kết quả JSON từ Glasser: {read_err}",
                    handle=handle,
                )
            finally:
                if temp_out.exists():
                    try:
                        temp_out.unlink()
                    except OSError:
                        pass
        elif temp_out.exists():
            try:
                temp_out.unlink()
            except OSError:
                pass

        if glasser_err:
            if error_collector is not None:
                error_collector.append(glasser_err)
            log_msg = f"    [!] Glasser lỗi cho {handle}: {glasser_err.message}"
            print(log_msg)
            if progress_cb:
                progress_cb(log_msg)

        expired = read_cached(
            cache_key,
            cache_dir=cache_dir,
            legacy_cache=legacy_cache,
            allow_expired=True,
        )
        if expired is None and cache_key != handle:
            expired = read_cached(
                handle,
                cache_dir=cache_dir,
                legacy_cache=legacy_cache,
                allow_expired=True,
            )
        if expired is not None:
            reels, _status, _src_label = expired
            if reels:
                fallback_msg = f"    [!] Glasser lỗi; dùng lại cache cũ ({len(reels)} reel) cho {handle}."
                print(fallback_msg)
                if progress_cb:
                    progress_cb(f"[cache-fallback] {handle}: Glasser lỗi, dùng lại cache cũ ({len(reels)} reel)")
                return reels

        return []


def run_keyword_search(
    platform: str,
    query: str,
    reqs: Sequence[Tuple[str, str, int, Dict[str, Any], str]],
    *,
    cache_dir: Optional[Path] = None,
    include_pages: bool = True,
    log: Optional[Callable[[str], None]] = None,
    task_id: Optional[str] = None,
    aggregator: Optional[ErrorAggregator] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    sub_action: str = "keyword_search",
    cache_sub_action: str = "keyword_cache",
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Execute keyword search requests via Glasser and normalize deduplicated items."""
    if not reqs:
        return [], None

    run_json = glasser_fn or glasser.run_glasser_json
    videos: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()
    src: Optional[str] = None
    err: Optional[Exception] = None

    for idx, (provider, endpoint, version, payload, parser_kind) in enumerate(reqs):
        if idx > 0 and not include_pages and (videos or err is not None):
            break
        if run_json is glasser.run_glasser_json:
            q_data, q_src, q_err = run_json(
                provider=provider,
                endpoint=endpoint,
                version=version,
                payload=payload,
                cache_dir=cache_dir,
                task_id=task_id,
                sub_action=sub_action,
                cache_sub_action=cache_sub_action,
                ctx=ctx,
            )
        else:
            q_data, q_src, q_err = run_json(provider, endpoint, version, payload, cache_dir, task_id=task_id)
        if q_data is not None:
            for item in normalize.normalize_search_result(parser_kind, q_data, query, platform):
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


def fetch_reel_transcript(
    reel_url: str,
    video_id: Optional[str] = None,
    timeout: float = 35.0,
    ctx: Optional[runtime.EngineContext] = None,
) -> Optional[str]:
    """Fetch transcript for a supported video URL via Glasser ScrapeCreators with DB cache."""
    from loop.viral_analyzer.cache import (
        NO_TRANSCRIPT_SENTINEL,
        get_cached_transcript,
        save_cached_transcript,
    )

    if not reel_url:
        return None
    if platforms._is_short_redirect_url(reel_url) or not platforms.resolve_transcript_endpoint(reel_url):
        prev_vid = platforms.extract_video_id(reel_url)
        canon = platforms.canonicalize_reel_url(reel_url, resolve_redirects=True)
        if canon and canon[0] != reel_url:
            reel_url = canon[0]
            if not video_id or (prev_vid and video_id == prev_vid):
                video_id = platforms.extract_video_id(reel_url)
    resolved = platforms.resolve_transcript_endpoint(reel_url)
    if not resolved:
        return None
    platform, endpoint, version = resolved

    eng_ctx = ctx or runtime.default_context()
    runner = runtime.get_glasser_runner() or glasser.run_glasser_cli
    vid = video_id or platforms.extract_video_id(reel_url)
    url_hash = hashlib.sha256(reel_url.encode("utf-8")).hexdigest()[:16]
    key_id = vid or url_hash

    with eng_ctx.single_flight.acquire(f"transcript:{platform}:{key_id}"):
        if vid:
            cached = get_cached_transcript(vid, include_negative=True, platform=platform)
            if cached:
                runtime.record_cost_event(
                    provider="scrapecreators",
                    endpoint=endpoint,
                    cost_micro=0,
                    cache_hit=True,
                    sub_action="transcript_cache",
                )
                return None if cached == NO_TRANSCRIPT_SENTINEL else cached

        temp_out = runtime.unique_temp_path(f"glasser_tr_{key_id}", ".json")
        idempotency_key = f"tr-{platform}-{key_id}-{int(time.time() // 86400)}"

        try:
            with eng_ctx.glasser_semaphore:
                res = runner(
                    provider="scrapecreators",
                    endpoint=endpoint,
                    version=version,
                    payload={"url": reel_url},
                    idempotency_key=idempotency_key,
                    out_file=temp_out,
                    timeout=timeout,
                    sub_action="transcript",
                )
            if res.get("not_found"):
                return None

            http_status = res.get("http_status")
            data: Any = None
            if temp_out.exists() and temp_out.stat().st_size > 0:
                with open(temp_out, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    clean_tr = normalize.extract_transcript_text(data, platform)
                    if clean_tr:
                        if vid:
                            save_cached_transcript(vid, clean_tr, url=reel_url, platform=platform)
                        return clean_tr
                    if isinstance(data, dict) and (data.get("error") or data.get("message")):
                        logger.warning(
                            "Glasser transcript error for %s: %s",
                            reel_url,
                            data.get("message") or data.get("error"),
                        )

            if vid and (
                http_status in (400, 404)
                or (http_status == 200 and temp_out.exists() and not (isinstance(data, dict) and data.get("error")))
            ):
                save_cached_transcript(vid, NO_TRANSCRIPT_SENTINEL, url=reel_url, platform=platform)
        except glasser.GlasserPolicyError as exc:
            logger.warning("Glasser transcript blocked for %s: %s", reel_url, exc)
        except Exception as exc:
            logger.warning("Glasser transcript failed for %s: %s", reel_url, exc)
        finally:
            if temp_out.exists():
                try:
                    temp_out.unlink()
                except OSError:
                    pass
    return None
