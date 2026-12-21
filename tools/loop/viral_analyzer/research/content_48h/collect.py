"""Domain collect facade for content_48h_research (re-exports shared viral_analyzer.collect)."""

from loop.viral_analyzer.collect import (
    _normalize_profile_reels,
    _resolve_profile_query,
    fetch_target_reels,
    resolve_profile_cache_keys,
)

__all__ = [
    "_normalize_profile_reels",
    "_resolve_profile_query",
    "fetch_target_reels",
    "resolve_profile_cache_keys",
]
