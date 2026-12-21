"""Time-sensitive, geo-scoped celebrity video activity research engine."""

from __future__ import annotations

from loop.viral_analyzer.research.celebrity.collect import (
    build_celebrity_queries,
    build_platform_requests,
    collect_celebrity_profiles,
    search_celebrity_platform,
)
from loop.viral_analyzer.research.celebrity.config import (
    ACTIVITY_RULES,
    CelebrityResearchConfig,
    CelebritySpec,
    DEFAULT_PLATFORMS,
    GEO_PRESETS,
    SUPPORTED_PLATFORMS,
    WINDOW_PRESETS,
    load_celebrities_config,
    resolve_geo,
    resolve_window,
)
from loop.viral_analyzer.research.celebrity.pipeline import (
    classify_activity,
    run_celebrity_research,
    score_activity,
)

__all__ = [
    "ACTIVITY_RULES",
    "CelebrityResearchConfig",
    "CelebritySpec",
    "DEFAULT_PLATFORMS",
    "GEO_PRESETS",
    "SUPPORTED_PLATFORMS",
    "WINDOW_PRESETS",
    "build_celebrity_queries",
    "build_platform_requests",
    "classify_activity",
    "collect_celebrity_profiles",
    "load_celebrities_config",
    "resolve_geo",
    "resolve_window",
    "run_celebrity_research",
    "score_activity",
    "search_celebrity_platform",
]
