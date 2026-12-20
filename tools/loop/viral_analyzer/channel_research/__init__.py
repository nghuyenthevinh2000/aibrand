"""Public facade for channel_research (single-channel reverse engineering)."""

from loop.viral_analyzer.channel_research.config import ChannelResearchConfig
from loop.viral_analyzer.channel_research.pipeline import (
    analyze_channel_history,
    build_time_blocks,
    detect_turning_points,
    run_channel_research,
)

__all__ = [
    "ChannelResearchConfig",
    "analyze_channel_history",
    "build_time_blocks",
    "detect_turning_points",
    "run_channel_research",
]
