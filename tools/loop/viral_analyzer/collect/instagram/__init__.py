"""Instagram collectible objects: channel, reels, keyword_search."""

import re

from loop.viral_analyzer.collect.instagram import channel, keyword_search, reels
from loop.viral_analyzer.collect.platforms import PlatformSpec

PLATFORM_SPEC = PlatformSpec(
    name="instagram",
    domains=("instagram.com", "instagr.am"),
    reel_patterns=(
        re.compile(r"https?://(?:www\.)?instagram\.com/(?:[a-zA-Z0-9_.-]+/)?reels?/([a-zA-Z0-9_-]+)", re.I),
        re.compile(r"https?://(?:www\.)?instagram\.com/(?:[a-zA-Z0-9_.-]+/)?(?:p|tv)/([a-zA-Z0-9_-]+)", re.I),
    ),
    handle_fn=channel.parse_handle,
    fallback_url_fn=lambda vid, _h="": f"https://www.instagram.com/reel/{vid}/",
    default_profile_url_fn=lambda h: f"https://www.instagram.com/{h.lstrip('@')}/",
    profile_query_fn=reels.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v2/instagram/media/transcript", 6),
    transcript_url_re=re.compile(
        r"^https?://(?:[\w.-]+\.)?instagram\.com/(?:[\w.-]+/)?(?:reels?|p|tv)/[A-Za-z0-9_-]+",
        re.I,
    ),
    normalize_profile_fn=reels.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search,
)

__all__ = ["PLATFORM_SPEC", "channel", "keyword_search", "reels"]
