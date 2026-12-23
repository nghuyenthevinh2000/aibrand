"""Consolidated per-platform collection package and shared acquisition facade.

Platform subpackages (uniform ``channel`` / ``content`` / ``keyword_search`` layout):
- ``facebook``: channel, content, cdp_reels, comments, interactions, keyword_search
- ``youtube``: channel, content, keyword_search
- ``tiktok``: channel, content, keyword_search
- ``instagram``: channel, content, keyword_search
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from loop.viral_analyzer.collect import (
    cdp,
    enrichment,
    facebook,
    glasser_runner,
    instagram,
    media,
    normalize,
    platforms,
    tiktok,
    urls,
    youtube,
)
urls.install_ipv4_opener()
from loop.viral_analyzer.collect.glasser_runner import (
    _normalize_profile_reels,
    _resolve_profile_query,
    fetch_target_reels,
    resolve_profile_cache_keys,
)

PLATFORMS: Dict[str, Any] = {
    "facebook": facebook,
    "youtube": youtube,
    "tiktok": tiktok,
    "instagram": instagram,
}


def get_platform(name: str) -> Optional[Any]:
    """Return the platform collect subpackage for ``name`` (or None if unsupported)."""
    return PLATFORMS.get((name or "").strip().lower())


def __getattr__(name: str) -> Any:
    if name in ("read_cached_reels", "write_cached_reels"):
        from loop.viral_analyzer import cache

        return getattr(cache, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "PLATFORMS",
    "_normalize_profile_reels",
    "_resolve_profile_query",
    "cdp",
    "enrichment",
    "facebook",
    "fetch_target_reels",
    "get_platform",
    "glasser_runner",
    "instagram",
    "media",
    "normalize",
    "platforms",
    "read_cached_reels",
    "resolve_profile_cache_keys",
    "tiktok",
    "urls",
    "write_cached_reels",
    "youtube",
]
