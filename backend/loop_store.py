"""PostgreSQL CacheStore adapter for loop.viral_analyzer.

Owns all SQL against backend's `profile_cache`, `videos`, and `metric_snapshots` tables.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple


class PostgresCacheStore:
    """Backend-owned PostgreSQL implementation of `loop.viral_analyzer.cache.CacheStore`."""

    def get_kv(
        self,
        keys: List[str],
        ttl_seconds: float,
        allow_expired: bool = False,
    ) -> Dict[str, Tuple[str, str, float, int]]:
        if not keys:
            return {}
        from backend.db import ro

        now_ts = time.time()
        with ro() as conn:
            rows = conn.execute(
                "SELECT handle, reels_json, status, fetched_at, reel_count "
                "FROM profile_cache WHERE handle = ANY(%s)",
                (keys,),
            ).fetchall()
        out: Dict[str, Tuple[str, str, float, int]] = {}
        for handle, reels_json, status, fetched_at, reel_count in rows:
            ts_val = float(fetched_at or 0.0)
            is_fresh = ttl_seconds <= 0 or (now_ts - ts_val) <= ttl_seconds
            if not (is_fresh or allow_expired):
                continue
            out[handle] = (
                reels_json if isinstance(reels_json, str) else "[]",
                status or "ok",
                ts_val,
                int(reel_count or 0),
            )
        return out

    def put_kv(self, rows: List[Tuple[Any, ...]]) -> None:
        if not rows:
            return
        from backend.db import tx
        from loop.viral_analyzer.cache import now_iso

        default_ts = time.time()
        iso = now_iso()
        params = []
        for row in rows:
            handle, profile_url, reels_json, status, reel_count = row[:5]
            fetched_at = float(row[5]) if len(row) > 5 and row[5] is not None else default_ts
            params.append((
                handle,
                profile_url or "",
                reels_json,
                status or "ok",
                int(reel_count or 0),
                fetched_at,
                iso,
            ))

        with tx() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO profile_cache (handle, profile_url, reels_json, status, reel_count, fetched_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(handle) DO UPDATE SET
                        profile_url = CASE WHEN EXCLUDED.profile_url != '' THEN EXCLUDED.profile_url ELSE profile_cache.profile_url END,
                        reels_json = EXCLUDED.reels_json,
                        status = EXCLUDED.status,
                        reel_count = EXCLUDED.reel_count,
                        fetched_at = EXCLUDED.fetched_at,
                        updated_at = EXCLUDED.updated_at
                    """,
                    params,
                )

    def get_transcript(
        self,
        video_id: str,
        platform: Optional[str] = None,
        include_negative: bool = False,
    ) -> Optional[str]:
        from backend.db import ro
        from loop.viral_analyzer.cache import NO_TRANSCRIPT_SENTINEL

        with ro() as conn:
            row = conn.execute(
                "SELECT transcript FROM videos WHERE id = %s OR video_id = %s "
                "ORDER BY transcribed_at DESC NULLS LAST LIMIT 1",
                (f"{platform or 'facebook'}:{video_id}", str(video_id)),
            ).fetchone()
            if row and row[0]:
                val = str(row[0])
                if val == NO_TRANSCRIPT_SENTINEL and not include_negative:
                    return None
                return val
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
        from backend.db import tx
        from loop.viral_analyzer.cache import now_iso
        from loop.viral_analyzer.collect.platforms import detect_platform, fallback_video_url

        eff_platform = (platform or (detect_platform(url) if url else "") or "facebook").strip().lower()
        if eff_platform not in {"facebook", "youtube", "tiktok", "instagram"}:
            eff_platform = "facebook"
        primary_id = f"{eff_platform}:{video_id}"
        fallback_url = fallback_video_url(eff_platform, video_id, author_handle=author_handle)
        now_ts = now_iso()
        with tx() as conn:
            conn.execute(
                """
                INSERT INTO videos (
                    id, platform, video_id, url, author_handle, title,
                    transcript, transcribed_at, first_seen_at, last_scraped_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(id) DO UPDATE SET
                    transcript = EXCLUDED.transcript,
                    transcribed_at = EXCLUDED.transcribed_at
                """,
                (
                    primary_id,
                    eff_platform,
                    video_id,
                    url or fallback_url,
                    author_handle or "unknown",
                    title or "",
                    transcript,
                    now_ts,
                    now_ts,
                    now_ts,
                ),
            )

    def lookup_author_handle(self, url: str, video_id: str = "") -> str:
        from backend.db import ro

        with ro() as conn:
            row = conn.execute(
                "SELECT author_handle FROM videos WHERE url = %s OR (%s <> '' AND video_id = %s) LIMIT 1",
                (url, video_id or "", video_id or ""),
            ).fetchone()
            if row and row[0] and str(row[0]).strip() not in {"saved_reel", "unknown"}:
                return str(row[0]).strip().lstrip("@")
        return ""

    def save_reels(self, reels: List[Dict[str, Any]]) -> None:
        if not reels:
            return
        from backend.db import tx
        from loop.viral_analyzer.cache import now_iso

        now_ts = now_iso()
        prepared: List[Tuple[str, str, Dict[str, Any]]] = []
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        for r in reels:
            url = str(r.get("url") or "").strip()
            vid = str(r.get("video_id") or "").strip()
            if not url or not vid:
                continue
            platform = str(r.get("platform") or "facebook").strip().lower()
            if platform not in {"facebook", "youtube", "tiktok", "instagram"}:
                platform = "facebook"
            primary_id = f"{platform}:{vid}"
            if primary_id in seen_ids or url in seen_urls:
                continue
            seen_ids.add(primary_id)
            seen_urls.add(url)
            prepared.append((primary_id, platform, r))

        if not prepared:
            return

        with tx() as conn:
            with conn.cursor() as cur:
                existing_by_url = dict(
                    cur.execute(
                        "SELECT url, id FROM videos WHERE url = ANY(%s)",
                        ([str(r["url"]).strip() for _, _, r in prepared],),
                    ).fetchall()
                )
                resolved: List[Tuple[str, str, Dict[str, Any]]] = []
                resolved_ids: set[str] = set()
                for primary_id, platform, r in prepared:
                    eff_id = existing_by_url.get(str(r["url"]).strip(), primary_id)
                    if eff_id in resolved_ids:
                        continue
                    resolved_ids.add(eff_id)
                    resolved.append((eff_id, platform, r))

                video_rows: List[Tuple[Any, ...]] = [
                    (
                        eff_id,
                        platform,
                        r["video_id"],
                        str(r["url"]).strip(),
                        r["author_handle"],
                        r["title"],
                        r["current_pool"],
                        r["published_at"],
                        now_ts,
                        now_ts,
                        r.get("transcript"),
                        now_ts if r.get("transcript") else None,
                    )
                    for eff_id, platform, r in resolved
                ]
                primary_ids = [eff_id for eff_id, _, _ in resolved]
                cur.executemany(
                    """
                    INSERT INTO videos (
                        id, platform, video_id, url, author_handle, title,
                        current_pool, published_at, first_seen_at, last_scraped_at,
                        transcript, transcribed_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(id) DO UPDATE SET
                        current_pool = EXCLUDED.current_pool,
                        last_scraped_at = EXCLUDED.last_scraped_at,
                        title = EXCLUDED.title,
                        transcript = COALESCE(EXCLUDED.transcript, videos.transcript),
                        transcribed_at = COALESCE(EXCLUDED.transcribed_at, videos.transcribed_at)
                    """,
                    video_rows,
                )

                prev_rows = cur.execute(
                    "SELECT DISTINCT ON (video_id) video_id, velocity_per_hour "
                    "FROM metric_snapshots WHERE video_id = ANY(%s) ORDER BY video_id, id DESC",
                    (primary_ids,),
                ).fetchall()
                prev_vel: Dict[str, float] = {row[0]: float(row[1] or 0.0) for row in prev_rows}

                snap_rows: List[Tuple[Any, ...]] = []
                for primary_id, _platform, r in resolved:
                    velocity = float(r.get("velocity_per_hour") or 0.0)
                    acceleration = round(velocity - prev_vel[primary_id], 2) if primary_id in prev_vel else 0.0
                    prev_vel[primary_id] = velocity
                    snap_rows.append((
                        primary_id,
                        now_ts,
                        r["views"],
                        r["likes"],
                        r["comments"],
                        r["shares"],
                        r["current_pool"],
                        velocity,
                        acceleration,
                        r.get("comment_ratio", 0.0),
                    ))

                cur.executemany(
                    """
                    INSERT INTO metric_snapshots (
                        video_id, timestamp, views, likes, comments, shares,
                        pool_level, velocity_per_hour, acceleration, comment_ratio
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    snap_rows,
                )
