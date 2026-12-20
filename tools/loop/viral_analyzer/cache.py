"""Centralized cache and persistence facade for Viral Reels Analyzer.

`loop` itself is pure logic and defaults to `JsonCacheStore` (atomic JSON files).
Host applications (such as `backend`) can register a `CacheStore` implementation
(e.g. `PostgresCacheStore`) via `set_default_store()`.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Protocol, Tuple

from loop.viral_analyzer import runtime
from loop.viral_analyzer.collect.platforms import detect_platform, fallback_video_url

CURRENT_DIR = Path(__file__).parent.resolve()
WORKSPACE = CURRENT_DIR.parents[2]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_runs_root() -> Path:
    if os.environ.get("VIRAL_APP_RUNS"):
        return Path(os.environ["VIRAL_APP_RUNS"])
    return Path.cwd() / "local" / "app-runs"


def default_video_dir() -> Path:
    if os.environ.get("VIRAL_APP_VIDEO_DIR"):
        return Path(os.environ["VIRAL_APP_VIDEO_DIR"])
    return default_runs_root() / "cache" / "videos"


NO_TRANSCRIPT_SENTINEL = "__NO_TRANSCRIPT__"
_CREATOR_CACHE_TTL_SECONDS = 30 * 86400


class CacheStore(Protocol):
    """Storage backend contract for Viral Analyzer caches and reel history."""

    def get_kv(
        self,
        keys: List[str],
        ttl_seconds: float,
        allow_expired: bool = False,
    ) -> Dict[str, Tuple[str, str, float, int]]:
        """Return `{key: (reels_json, status, fetched_at, reel_count)}` for non-expired hits."""
        ...

    def put_kv(self, rows: List[Tuple[str, str, str, str, int]]) -> None:
        """Upsert `(handle, profile_url, reels_json, status, reel_count[, fetched_at])` rows."""
        ...

    def get_transcript(
        self,
        video_id: str,
        platform: Optional[str] = None,
        include_negative: bool = False,
    ) -> Optional[str]:
        ...

    def save_transcript(
        self,
        video_id: str,
        transcript: str,
        url: Optional[str] = None,
        author_handle: str = "",
        title: str = "",
        platform: Optional[str] = None,
    ) -> None:
        ...

    def lookup_author_handle(self, url: str, video_id: str = "") -> str:
        ...

    def save_reels(self, reels: List[Dict[str, Any]]) -> None:
        ...


class JsonCacheStore:
    """Pure-stdlib atomic JSON file CacheStore for standalone CLI and tests."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else (default_runs_root() / "cache" / "json_store")
        self._lock = threading.Lock()

    def _kv_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / "kv" / f"{digest}.json"

    def _transcript_path(self, platform: str, video_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{platform}_{video_id}")
        return self.cache_dir / "transcripts" / f"{safe}.json"

    def _videos_path(self) -> Path:
        return self.cache_dir / "videos.json"

    def get_kv(
        self,
        keys: List[str],
        ttl_seconds: float,
        allow_expired: bool = False,
    ) -> Dict[str, Tuple[str, str, float, int]]:
        out: Dict[str, Tuple[str, str, float, int]] = {}
        now_ts = time.time()
        for key in keys:
            p = self._kv_path(key)
            if not p.exists():
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                fetched_at = float(doc.get("fetched_at") or 0.0)
                is_fresh = ttl_seconds <= 0 or (now_ts - fetched_at) <= ttl_seconds
                if not (is_fresh or allow_expired):
                    continue
                out[key] = (
                    str(doc.get("reels_json") or "[]"),
                    str(doc.get("status") or "ok"),
                    fetched_at,
                    int(doc.get("reel_count") or 0),
                )
            except Exception:
                continue
        return out

    def put_kv(self, rows: List[Tuple[Any, ...]]) -> None:
        if not rows:
            return
        default_ts = time.time()
        iso = now_iso()
        with self._lock:
            for row in rows:
                handle, profile_url, reels_json, status, reel_count = row[:5]
                fetched_at = float(row[5]) if len(row) > 5 and row[5] is not None else default_ts
                p = self._kv_path(str(handle))
                existing_url = ""
                if not profile_url and p.exists():
                    try:
                        existing_url = str(json.loads(p.read_text(encoding="utf-8")).get("profile_url") or "")
                    except Exception:
                        pass
                runtime.atomic_write_json(
                    p,
                    {
                        "handle": handle,
                        "profile_url": profile_url or existing_url,
                        "reels_json": reels_json,
                        "status": status or "ok",
                        "reel_count": int(reel_count or 0),
                        "fetched_at": fetched_at,
                        "updated_at": iso,
                    },
                )

    def get_transcript(
        self,
        video_id: str,
        platform: Optional[str] = None,
        include_negative: bool = False,
    ) -> Optional[str]:
        if not video_id:
            return None
        plat = (platform or "facebook").strip().lower()
        candidates = [self._transcript_path(plat, str(video_id))]
        if platform is None:
            for alt in ("youtube", "tiktok", "instagram"):
                if alt != plat:
                    candidates.append(self._transcript_path(alt, str(video_id)))
        for p in candidates:
            if not p.exists():
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                val = str(doc.get("transcript") or "")
                if not val:
                    continue
                if val == NO_TRANSCRIPT_SENTINEL and not include_negative:
                    return None
                return val
            except Exception:
                continue
        return None

    def save_transcript(
        self,
        video_id: str,
        transcript: str,
        url: Optional[str] = None,
        author_handle: str = "",
        title: str = "",
        platform: Optional[str] = None,
    ) -> None:
        if not video_id or not transcript:
            return
        eff_platform = (platform or (detect_platform(url) if url else "") or "facebook").strip().lower()
        if eff_platform not in {"facebook", "youtube", "tiktok", "instagram"}:
            eff_platform = "facebook"
        p = self._transcript_path(eff_platform, str(video_id))
        with self._lock:
            runtime.atomic_write_json(
                p,
                {
                    "id": f"{eff_platform}:{video_id}",
                    "platform": eff_platform,
                    "video_id": str(video_id),
                    "url": url or fallback_video_url(eff_platform, video_id, author_handle=author_handle),
                    "author_handle": author_handle or "unknown",
                    "title": title or "",
                    "transcript": transcript,
                    "transcribed_at": now_iso(),
                },
            )

    def _load_videos_index(self) -> Dict[str, Dict[str, Any]]:
        vp = self._videos_path()
        if not vp.exists():
            return {}
        try:
            data = json.loads(vp.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def lookup_author_handle(self, url: str, video_id: str = "") -> str:
        index = self._load_videos_index()
        for rec in index.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("url") == url or (video_id and rec.get("video_id") == video_id):
                handle = str(rec.get("author_handle") or "").strip()
                if handle and handle not in {"saved_reel", "unknown"}:
                    return handle.lstrip("@")
        return ""

    def save_reels(self, reels: List[Dict[str, Any]]) -> None:
        if not reels:
            return
        now_ts = now_iso()
        with self._lock:
            index = self._load_videos_index()
            for r in reels:
                url = str(r.get("url") or "").strip()
                vid = str(r.get("video_id") or "").strip()
                if not url or not vid:
                    continue
                platform = str(r.get("platform") or "facebook").strip().lower()
                if platform not in {"facebook", "youtube", "tiktok", "instagram"}:
                    platform = "facebook"
                primary_id = f"{platform}:{vid}"
                prev = index.get(primary_id, {})
                prev_vel = prev.get("velocity_per_hour")
                velocity = float(r.get("velocity_per_hour") or 0.0)
                accel = round(velocity - float(prev_vel), 2) if prev_vel is not None else 0.0
                index[primary_id] = {
                    "id": primary_id,
                    "platform": platform,
                    "video_id": vid,
                    "url": url,
                    "author_handle": r.get("author_handle") or prev.get("author_handle") or "unknown",
                    "title": r.get("title") or prev.get("title") or "",
                    "current_pool": r.get("current_pool", prev.get("current_pool", 1)),
                    "published_at": r.get("published_at") or prev.get("published_at"),
                    "last_scraped_at": now_ts,
                    "transcript": r.get("transcript") or prev.get("transcript"),
                    "views": r.get("views", 0),
                    "velocity_per_hour": velocity,
                    "acceleration": accel,
                }
            runtime.atomic_write_json(self._videos_path(), index)


_DEFAULT_STORE: Optional[CacheStore] = None
_STORE_LOCK = threading.Lock()


def set_default_store(store: Optional[CacheStore]) -> None:
    """Register or reset the process-wide CacheStore implementation."""
    global _DEFAULT_STORE
    with _STORE_LOCK:
        _DEFAULT_STORE = store


def get_default_store() -> CacheStore:
    """Return the active CacheStore, defaulting lazily to JsonCacheStore."""
    global _DEFAULT_STORE
    with _STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = JsonCacheStore()
        return _DEFAULT_STORE


@contextmanager
def connect_db(*_args: Any, **_kwargs: Any) -> Iterator[Any]:
    """Deprecated compatibility stub; use CacheStore via set_default_store()."""
    raise RuntimeError("Direct DB connections are not managed by loop; configure a host CacheStore.")
    yield  # pragma: no cover


# -- Profile Reels & Follower Cache ------------------------------------------

def _tag_reels_source(reels: List[Dict[str, Any]], source: str) -> List[Dict[str, Any]]:
    for r in reels:
        if isinstance(r, dict):
            r["_source"] = source
    return reels


def _legacy_json_candidates(
    slug: str,
    cache_dir: Optional[Path] = None,
    legacy_cache: bool = False,
) -> List[Path]:
    dirs: List[Path] = []
    if cache_dir:
        dirs.append(Path(cache_dir))
    env_cache = os.environ.get("VIRAL_APP_CACHE_DIR")
    if env_cache and Path(env_cache) not in dirs:
        dirs.append(Path(env_cache))
    if legacy_cache:
        for extra in (default_runs_root() / "cache", Path("local/social-listening-test"), CURRENT_DIR):
            if extra not in dirs:
                dirs.append(extra)

    files: List[Path] = []
    for d in dirs:
        if not d or not d.exists() or d.is_file():
            continue
        for fname in (f"glasser_{slug}.json", f"temp_{slug}.json"):
            candidate = d / fname
            if candidate.exists() and candidate.stat().st_size > 10:
                files.append(candidate)
    return files


def _resolve_ttl_seconds(ttl_seconds: Optional[float]) -> float:
    if ttl_seconds is not None:
        return ttl_seconds
    return float(int(os.environ.get("VIRAL_APP_CACHE_TTL_HOURS", "24")) * 3600)


def _decode_cached_row(
    reels_json: Any,
    status: Optional[str],
    fetched_at: Any,
    ttl_seconds: float,
    now_ts: float,
    allow_expired: bool,
    source_tag: str,
) -> Optional[Tuple[List[Dict[str, Any]], str, str]]:
    clean_status = status or "ok"
    ts_val = float(fetched_at or 0.0)
    is_fresh = ttl_seconds <= 0 or (now_ts - ts_val) <= ttl_seconds
    if not (is_fresh or allow_expired):
        return None
    try:
        reels = json.loads(reels_json) if isinstance(reels_json, str) else reels_json
        if isinstance(reels, list):
            if allow_expired and not reels and clean_status != "not_found":
                return None
            return _tag_reels_source(reels, source_tag), clean_status, "database"
    except Exception:
        pass
    return None


def read_cached_reels_batch(
    handles: List[str],
    ttl_seconds: Optional[float] = None,
    allow_expired: bool = False,
) -> Dict[str, Tuple[List[Dict[str, Any]], str, str]]:
    """Batch-read profile reels from the active CacheStore keyed by handle."""
    clean_handles = [h for h in dict.fromkeys(handles) if h]
    if not clean_handles:
        return {}
    eff_ttl = _resolve_ttl_seconds(ttl_seconds)
    now_ts = time.time()
    source_tag = "cache_fallback" if allow_expired else "cache"
    raw_rows = get_default_store().get_kv(clean_handles, eff_ttl, allow_expired=allow_expired)
    out: Dict[str, Tuple[List[Dict[str, Any]], str, str]] = {}
    for handle, (reels_json, status, fetched_at, _cnt) in raw_rows.items():
        decoded = _decode_cached_row(reels_json, status, fetched_at, eff_ttl, now_ts, allow_expired, source_tag)
        if decoded is not None:
            out[handle] = decoded
    return out


def read_cached_reels(
    handle: str,
    cache_dir: Optional[Path] = None,
    legacy_cache: bool = False,
    ttl_seconds: Optional[float] = None,
    allow_expired: bool = False,
    **_kwargs: Any,
) -> Optional[Tuple[List[Dict[str, Any]], str, str]]:
    """Read profile reels from the active CacheStore (with legacy JSON auto-import)."""
    eff_ttl = _resolve_ttl_seconds(ttl_seconds)
    now_ts = time.time()
    slug = handle.replace(".", "_")
    source_tag = "cache_fallback" if allow_expired else "cache"

    hit = read_cached_reels_batch([handle], ttl_seconds=eff_ttl, allow_expired=allow_expired).get(handle)
    if hit is not None:
        return hit

    for c_path in _legacy_json_candidates(slug, cache_dir=cache_dir, legacy_cache=legacy_cache):
        mtime = c_path.stat().st_mtime
        is_fresh = eff_ttl <= 0 or (now_ts - mtime) <= eff_ttl
        if not is_fresh and not allow_expired:
            continue
        try:
            data = json.loads(c_path.read_text(encoding="utf-8"))
            reels = data.get("reels", [])
            status = data.get("status", "ok")
            if isinstance(reels, list) and (reels or status == "not_found"):
                write_cached_reels(
                    handle=handle,
                    reels=reels,
                    status=status,
                    fetched_at=mtime,
                )
                return _tag_reels_source(reels, source_tag), status, c_path.name
        except Exception:
            pass

    return None


def write_cached_reels_batch(
    entries: List[Tuple[str, List[Dict[str, Any]], str, str, Optional[float]]],
) -> None:
    """Batch-upsert profile reels into the active CacheStore."""
    if not entries:
        return
    default_ts = time.time()
    rows: List[Tuple[Any, ...]] = []
    for handle, reels, status, profile_url, fetched_at in entries:
        clean_reels = [
            {k: v for k, v in r.items() if k != "_source"} if isinstance(r, dict) else r
            for r in reels
        ]
        ts = float(fetched_at if fetched_at is not None else default_ts)
        rows.append((
            handle,
            profile_url or "",
            json.dumps(clean_reels, ensure_ascii=False),
            status or "ok",
            len(clean_reels),
            ts,
        ))
    get_default_store().put_kv(rows)


def write_cached_reels(
    handle: str,
    reels: List[Dict[str, Any]],
    status: str = "ok",
    profile_url: str = "",
    fetched_at: Optional[float] = None,
    **_kwargs: Any,
) -> None:
    """Upsert profile reels into the active CacheStore."""
    write_cached_reels_batch([(handle, reels, status, profile_url, fetched_at)])


def read_cached_followers(
    urls: List[str],
    ttl_seconds: float = _CREATOR_CACHE_TTL_SECONDS,
) -> Dict[str, int]:
    """Batch-read cached public follower counts keyed by creator URL (1-month TTL)."""
    clean_urls = [u for u in dict.fromkeys(urls) if u]
    if not clean_urls:
        return {}
    keys = [f"followers:{u}" for u in clean_urls]
    try:
        rows = get_default_store().get_kv(keys, ttl_seconds, allow_expired=False)
        out: Dict[str, int] = {}
        for handle, (_rj, _st, _fa, cnt) in rows.items():
            val = int(cnt or 0)
            if val > 0 and isinstance(handle, str) and handle.startswith("followers:"):
                out[handle[len("followers:"):]] = val
        return out
    except Exception:
        return {}


def write_cached_followers(entries: List[Tuple[str, int]]) -> None:
    """Batch-upsert creator follower counts into the active CacheStore."""
    rows = [(f"followers:{u}", u, "[]", "followers", int(cnt)) for u, cnt in entries if u and int(cnt or 0) > 0]
    if not rows:
        return
    try:
        get_default_store().put_kv(rows)
    except Exception:
        pass


def _read_profile_cache_json(keys: List[str], ttl_seconds: float) -> Dict[str, Any]:
    """Batch-read non-expired JSON payloads from the active CacheStore keyed by handle."""
    if not keys:
        return {}
    try:
        rows = get_default_store().get_kv(keys, ttl_seconds, allow_expired=False)
        out: Dict[str, Any] = {}
        for handle, (raw_json, _st, _fa, _cnt) in rows.items():
            payload = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
            if payload is not None:
                out[handle] = payload
        return out
    except Exception:
        return {}


def _write_profile_cache_json(rows: List[Tuple[str, str, str, str, int]]) -> None:
    """Batch-upsert `(handle, profile_url, reels_json, status, reel_count)` into the active CacheStore."""
    if not rows:
        return
    try:
        get_default_store().put_kv(rows)
    except Exception:
        pass


def read_cached_creator_top_videos(
    urls: List[str],
    ttl_seconds: float = _CREATOR_CACHE_TTL_SECONDS,
) -> Dict[str, List[Dict[str, Any]]]:
    """Batch-read cached creator top_videos (up to 3 with thumbnail_url) keyed by creator URL."""
    clean_urls = [u for u in dict.fromkeys(urls) if u]
    if not clean_urls:
        return {}
    prefix = "creator_top_videos:"
    raw_map = _read_profile_cache_json([f"{prefix}{u}" for u in clean_urls], ttl_seconds)
    out: Dict[str, List[Dict[str, Any]]] = {}
    for handle, payload in raw_map.items():
        if not handle.startswith(prefix) or not isinstance(payload, list):
            continue
        vids = [v for v in payload if isinstance(v, dict) and str(v.get("thumbnail_url") or "").strip()][:3]
        if vids:
            out[handle[len(prefix):]] = vids
    return out


def write_cached_creator_top_videos(entries: List[Tuple[str, List[Dict[str, Any]]]]) -> None:
    """Batch-upsert creator top_videos (up to 3 with thumbnail_url) into the active CacheStore."""
    rows: List[Tuple[str, str, str, str, int]] = []
    for u, vids in entries:
        if not u or not isinstance(vids, list):
            continue
        clean = [v for v in vids if isinstance(v, dict) and str(v.get("thumbnail_url") or "").strip()][:3]
        if clean:
            rows.append((f"creator_top_videos:{u}", u, json.dumps(clean, ensure_ascii=False), "creator_top_videos", len(clean)))
    _write_profile_cache_json(rows)


def read_cached_creator_relevance(
    keyword: str,
    urls: List[str],
    ttl_seconds: float = _CREATOR_CACHE_TTL_SECONDS,
) -> Dict[str, Dict[str, Any]]:
    """Batch-read cached creator relevance analysis for `(keyword, url)`."""
    kw = re.sub(r"\s+", " ", (keyword or "")).strip().lower()
    clean_urls = [u for u in dict.fromkeys(urls) if u]
    if not kw or not clean_urls:
        return {}
    prefix = f"creator_rel:{kw}:"
    raw_map = _read_profile_cache_json([f"{prefix}{u}" for u in clean_urls], ttl_seconds)
    out: Dict[str, Dict[str, Any]] = {}
    for handle, payload in raw_map.items():
        if not handle.startswith(prefix) or not isinstance(payload, dict):
            continue
        rel = str(payload.get("relevance") or "").strip()
        why = str(payload.get("why_relevant") or "").strip()
        score = payload.get("relevance_score")
        if rel or why or score is not None:
            entry: Dict[str, Any] = {"relevance": rel, "why_relevant": why}
            if score is not None:
                entry["relevance_score"] = int(score)
            out[handle[len(prefix):]] = entry
    return out


def write_cached_creator_relevance(keyword: str, entries: List[Tuple[Any, ...]]) -> None:
    """Batch-upsert creator relevance into the active CacheStore."""
    kw = re.sub(r"\s+", " ", (keyword or "")).strip().lower()
    if not kw:
        return
    rows: List[Tuple[str, str, str, str, int]] = []
    for item in entries:
        u, rel, why = item[0], item[1], item[2]
        score = item[3] if len(item) > 3 else None
        rel_s, why_s = str(rel or "").strip(), str(why or "").strip()
        if u and (rel_s or why_s or score is not None):
            doc: Dict[str, Any] = {"relevance": rel_s, "why_relevant": why_s}
            if score is not None:
                doc["relevance_score"] = int(score)
            payload = json.dumps(doc, ensure_ascii=False)
            rows.append((f"creator_rel:{kw}:{u}", u, payload, "creator_rel", 1))
    _write_profile_cache_json(rows)


def read_cached_hashtag_discovery(
    cache_key: str,
    ttl_seconds: float = 7 * 86400,
) -> Optional[Dict[str, Any]]:
    """Read cached hashtag discovery result keyed by normalized seed keywords."""
    clean = re.sub(r"\s+", " ", (cache_key or "")).strip().lower()
    if not clean:
        return None
    full_key = f"hashtag_disc:{clean}"
    payload = _read_profile_cache_json([full_key], ttl_seconds).get(full_key)
    return payload if isinstance(payload, dict) and isinstance(payload.get("hashtags"), list) else None


def write_cached_hashtag_discovery(cache_key: str, result: Dict[str, Any]) -> None:
    """Persist filtered hashtag discovery result into the active CacheStore."""
    clean = re.sub(r"\s+", " ", (cache_key or "")).strip().lower()
    if not clean or not isinstance(result, dict):
        return
    hashtags = result.get("hashtags") or []
    if not hashtags:
        return
    payload = json.dumps(
        {
            "hashtags": hashtags,
            "hashtag_list": result.get("hashtag_list") or [h.get("hashtag") for h in hashtags if h.get("hashtag")],
        },
        ensure_ascii=False,
    )
    _write_profile_cache_json([(f"hashtag_disc:{clean}", clean, payload, "hashtag_disc", len(hashtags))])


# -- Video & Snapshot Persistence --------------------------------------------

def get_cached_transcript(
    video_id: str,
    include_negative: bool = False,
    platform: Optional[str] = None,
    **_kwargs: Any,
) -> Optional[str]:
    """Retrieve previously transcribed text for a video from the active CacheStore."""
    try:
        return get_default_store().get_transcript(
            video_id=video_id,
            platform=platform,
            include_negative=include_negative,
        )
    except Exception:
        return None


def save_cached_transcript(
    video_id: str,
    transcript: str,
    url: Optional[str] = None,
    author_handle: str = "",
    title: str = "",
    platform: Optional[str] = None,
    **_kwargs: Any,
) -> None:
    """Save or update video transcript in the active CacheStore."""
    if not video_id or not transcript:
        return
    try:
        get_default_store().save_transcript(
            video_id=video_id,
            transcript=transcript,
            url=url,
            author_handle=author_handle,
            title=title,
            platform=platform,
        )
    except Exception:
        pass


def lookup_author_handle(url: str, video_id: str = "") -> str:
    """Look up a previously recorded author_handle for a video URL or ID."""
    try:
        return get_default_store().lookup_author_handle(url, video_id)
    except Exception:
        return ""


def persist_to_database(reels: List[Dict[str, Any]], **_kwargs: Any) -> None:
    """Batch-persist analyzed reels, transcripts, and snapshots to the active CacheStore."""
    if not reels:
        return
    from loop.viral_analyzer import profiling

    with profiling.span("cache", "persist_to_database"):
        get_default_store().save_reels(reels)
