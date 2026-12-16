"""Algorithmic inflow research across controlled social channels."""

from loop.viral_analyzer.inflow_research.collect import (
    build_fb_reels_tab_url,
    collect_channel_inflow,
    detect_auth_or_challenge,
    enrich_candidates_via_cdp,
    enrich_candidates_via_glasser,
    extract_reels_from_graphql,
    load_snapshots_from_path,
    parse_fb_reels_tab_dom,
)
from loop.viral_analyzer.inflow_research.config import (
    FEED_URLS,
    ChannelSpec,
    InflowConfig,
    load_channels_config,
)
from loop.viral_analyzer.inflow_research.interactions import (
    follow_page_on_channel,
    follow_pages,
    like_reel_on_channel,
    like_reels,
)
from loop.viral_analyzer.inflow_research.pipeline import (
    analyze_inflow,
    normalize_inflow_reel,
    render_inflow_markdown,
    run_inflow_research,
)

__all__ = [
    "ChannelSpec",
    "FEED_URLS",
    "InflowConfig",
    "analyze_inflow",
    "build_fb_reels_tab_url",
    "collect_channel_inflow",
    "detect_auth_or_challenge",
    "enrich_candidates_via_cdp",
    "enrich_candidates_via_glasser",
    "extract_reels_from_graphql",
    "follow_page_on_channel",
    "follow_pages",
    "like_reel_on_channel",
    "like_reels",
    "load_channels_config",
    "load_snapshots_from_path",
    "normalize_inflow_reel",
    "parse_fb_reels_tab_dom",
    "render_inflow_markdown",
    "run_inflow_research",
]
