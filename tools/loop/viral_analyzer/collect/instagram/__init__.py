"""Instagram collectible objects: channel, content, keyword_search."""

import re

from loop.viral_analyzer.collect.instagram import channel, content, keyword_search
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
    profile_query_fn=content.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v2/instagram/media/transcript", 6),
    transcript_url_re=re.compile(
        r"^https?://(?:[\w.-]+\.)?instagram\.com/(?:[\w.-]+/)?(?:reels?|p|tv)/[A-Za-z0-9_-]+",
        re.I,
    ),
    normalize_profile_fn=content.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search,
    profile_meta_query_fn=channel.profile_meta_query,
    extract_profile_meta_fn=lambda out, url="", handle="": channel.extract_profile_meta(out, handle=handle),
    extract_transcript_fn=content.extract_transcript,
)

__all__ = ["PLATFORM_SPEC", "channel", "content", "keyword_search"]
