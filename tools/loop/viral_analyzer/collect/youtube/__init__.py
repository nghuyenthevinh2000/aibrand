"""YouTube collectible objects: channel, video, keyword_search."""

import re

from loop.viral_analyzer.collect.platforms import PlatformSpec
from loop.viral_analyzer.collect.youtube import channel, keyword_search, video

PLATFORM_SPEC = PlatformSpec(
    name="youtube",
    domains=("youtube.com", "youtu.be"),
    reel_patterns=(
        re.compile(r"https?://(?:(?:www|m)\.)?youtube\.com/watch/?\?(?:[^#\s]*&)?v=([a-zA-Z0-9_-]{6,})", re.I),
        re.compile(r"https?://(?:(?:www|m)\.)?youtube\.com/shorts/([a-zA-Z0-9_-]{6,})", re.I),
        re.compile(r"https?://youtu\.be/([a-zA-Z0-9_-]{6,})", re.I),
    ),
    handle_fn=channel.parse_handle,
    fallback_url_fn=lambda vid, _h="": f"https://www.youtube.com/watch?v={vid}",
    default_profile_url_fn=lambda h: f"https://www.youtube.com/@{h.lstrip('@')}",
    profile_query_fn=video.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v1/youtube/video/transcript", 4),
    transcript_url_re=re.compile(
        r"^https?://(?:(?:[\w.-]+\.)?youtube\.com/(?:watch/?\?(?:[^#]*&)?v=|shorts/)[A-Za-z0-9_-]{6,}|youtu\.be/[A-Za-z0-9_-]{6,})",
        re.I,
    ),
    normalize_profile_fn=video.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search,
)

__all__ = ["PLATFORM_SPEC", "channel", "keyword_search", "video"]
