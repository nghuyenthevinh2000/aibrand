"""Facebook collectible objects: channel, reels, comments, interactions, keyword_search."""

import re

from loop.viral_analyzer.collect.facebook import (
    channel,
    comments,
    interactions,
    keyword_search,
    reels,
)
from loop.viral_analyzer.collect.platforms import PlatformSpec

PLATFORM_SPEC = PlatformSpec(
    name="facebook",
    domains=("facebook.com", "fb.com", "fb.watch"),
    reel_patterns=(
        re.compile(r"https?://(?:(?:www|m|web)\.)?facebook\.com/reel/(\d+)(?=[/?#]|$)", re.I),
        re.compile(r"https?://(?:(?:www|m|web)\.)?facebook\.com/share/[rvp]/([a-zA-Z0-9_-]+)(?=[/?#]|$)", re.I),
        re.compile(r"https?://(?:(?:www|m|web)\.)?facebook\.com/watch/?\?(?:[^#\s]*&)?v=(\d+)", re.I),
        re.compile(r"https?://(?:(?:www|m|web)\.)?facebook\.com/[^/?#\s]+/videos/(?:[^/?#\s]+/)?(\d+)(?=[/?#]|$)", re.I),
        re.compile(
            r"https?://(?:(?:www|m|web)\.)?facebook\.com/(?:groups/[^/?#\s]+|[^/?#\s]+)/posts/(?:[^/?#\s]+/)?(\d+|pfbid[a-zA-Z0-9]+)(?=[/?#]|$)",
            re.I,
        ),
        re.compile(
            r"https?://(?:(?:www|m|web)\.)?facebook\.com/permalink\.php\?(?:[^#\s]*&)?story_fbid=(\d+|pfbid[a-zA-Z0-9]+)",
            re.I,
        ),
        re.compile(r"https?://(?:(?:www|m|web)\.)?facebook\.com/ads/library/\?(?:[^#\s]*&)?id=(\d+)", re.I),
        re.compile(r"https?://fb\.watch/([a-zA-Z0-9_-]+)", re.I),
    ),
    handle_fn=channel.parse_handle,
    fallback_url_fn=lambda vid, _h="": f"https://www.facebook.com/reel/{vid}",
    default_profile_url_fn=lambda h: f"https://www.facebook.com/{h}",
    profile_query_fn=reels.build_profile_query,
    search_queries_fn=keyword_search.default_search_queries,
    transcript_endpoint=("/v1/facebook/post/transcript", 4),
    transcript_url_re=re.compile(
        r"^https?://(?:[\w.-]+\.)?facebook\.com/(?:"
        r"reel/\d+(?=[/?#]|$)"
        r"|[^/?#]+/videos/(?:[^/?#]+/)?\d+(?=[/?#]|$)"
        r"|(?:groups/[^/?#]+|[^/?#]+)/posts/(?:[^/?#]+/)?(?:\d+|pfbid[A-Za-z0-9]+)(?=[/?#]|$)"
        r"|watch/?\?(?:[^#]*&)?v=\d+"
        r"|permalink\.php\?(?:[^#]*&)?story_fbid=(?:\d+|pfbid[A-Za-z0-9]+)"
        r")",
        re.I,
    ),
    normalize_profile_fn=reels.normalize_profile,
    normalize_search_fn=keyword_search.normalize_search_ads,
)

__all__ = [
    "PLATFORM_SPEC",
    "channel",
    "comments",
    "interactions",
    "keyword_search",
    "reels",
]
