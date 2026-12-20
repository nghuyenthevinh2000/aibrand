"""TikTok collectible objects: channel, video, keyword_search."""

import re

from loop.viral_analyzer.collect.platforms import PlatformSpec
from loop.viral_analyzer.collect.tiktok import channel, keyword_search, video

PLATFORM_SPEC = PlatformSpec(
    name="tiktok",
    domains=("tiktok.com",),
    reel_patterns=(
        re.compile(r"https?://(?:www\.)?tiktok\.com/@[\w.-]+/(?:video|photo)/(\d+)", re.I),
        re.compile(r"https?://(?:vm|vt)\.tiktok\.com/([a-zA-Z0-9_-]+)", re.I),
        re.compile(r"https?://(?:www\.)?tiktok\.com/t/([a-zA-Z0-9_-]+)", re.I),
    ),
    handle_fn=channel.parse_handle,
    fallback_url_fn=lambda vid, h="": (
        f"https://www.tiktok.com/@{str(h).strip().lstrip('@')}/video/{vid}"
        if str(h or "").strip().lstrip("@")
        else f"https://www.tiktok.com/video/{vid}"
    ),
    default_profile_url_fn=lambda h: f"https://www.tiktok.com/@{h.lstrip('@')}",
    profile_query_fn=video.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v1/tiktok/video/transcript", 4),
    transcript_url_re=re.compile(
        r"^https?://(?:[\w.-]+\.)?tiktok\.com/(?:@[\w.-]+/(?:video|photo)/\d+|t/[A-Za-z0-9_-]+|[A-Za-z0-9_-]+)",
        re.I,
    ),
    normalize_profile_fn=video.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search,
)

__all__ = ["PLATFORM_SPEC", "channel", "keyword_search", "video"]
