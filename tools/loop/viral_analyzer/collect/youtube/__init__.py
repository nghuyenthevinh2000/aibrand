"""YouTube collectible objects: channel, content, keyword_search."""

import re

from loop.viral_analyzer.collect.platforms import PlatformSpec
from loop.viral_analyzer.collect.youtube import channel, content, keyword_search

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
    profile_query_fn=content.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v1/youtube/video/transcript", 4),
    transcript_url_re=re.compile(
        r"^https?://(?:(?:[\w.-]+\.)?youtube\.com/(?:watch/?\?(?:[^#]*&)?v=|shorts/)[A-Za-z0-9_-]{6,}|youtu\.be/[A-Za-z0-9_-]{6,})",
        re.I,
    ),
    normalize_profile_fn=content.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search,
    canonicalize_url_fn=content.canonicalize_url,
    profile_meta_query_fn=channel.profile_meta_query,
    extract_profile_meta_fn=lambda out, url="", handle="": channel.extract_profile_meta(out, handle=handle),
    parse_followers_html_fn=channel.parse_followers_from_html,
    parse_engagement_html_fn=content.parse_engagement_from_html,
    extract_transcript_fn=content.extract_transcript,
    reels_tab_url_fn=channel.build_reels_tab_url,
    parse_top_videos_html_fn=channel.parse_top_videos_from_html,
    fetch_headers_fn=channel.fetch_headers,
)

__all__ = ["PLATFORM_SPEC", "channel", "content", "keyword_search"]
