"""Research Engine entrypoints re-exporting canonical viral_analyzer pipelines & job orchestration."""

from backend.research_engine.research import (
    AGENT_PRESETS,
    STORE,
    configured_agent,
    create_job,
    resolve_agent,
    run_job,
)
from loop.viral_analyzer.research.keyword.pipeline import (
    expand_keyword,
    run_viral_video_search,
)
from loop.viral_analyzer.research.content_48h.pipeline import (
    run_content_48h_research,
)
from loop.viral_analyzer.research.video.pipeline import (
    analyze_video_structure,
    build_video_structure_prompt,
    extract_video_id,
    format_director_prompt,
    heuristic_video_analyses,
    is_reel_url,
    normalize_video_analyses,
    parse_video_analyses,
    research_reels,
    research_single_reel,
)

__all__ = [
    "AGENT_PRESETS",
    "STORE",
    "analyze_video_structure",
    "build_video_structure_prompt",
    "configured_agent",
    "create_job",
    "expand_keyword",
    "extract_video_id",
    "format_director_prompt",
    "heuristic_video_analyses",
    "is_reel_url",
    "normalize_video_analyses",
    "parse_video_analyses",
    "research_reels",
    "research_single_reel",
    "resolve_agent",
    "run_job",
    "run_content_48h_research",
    "run_viral_video_search",
]
