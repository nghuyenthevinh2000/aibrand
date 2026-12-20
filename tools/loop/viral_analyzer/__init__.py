"""Standardized Viral Analyzer Engine.

Subpackages:
- ``content_48h_research``: 48h creator/channel scraper, 5-pool classification, and runner
- ``channel_research``: Single-channel reverse engineering (time blocks, turning points, formats, flops, hooks, monetization)
- ``video_research``: Single-reel visuals, topic prompts, 7-day retention, and transcription
- ``keyword_research``: Cross-platform keyword search, campaign hashtag verification, and gated scraping
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional, Tuple

_LAZY_EXPORTS: Dict[str, Tuple[str, Optional[str]]] = {
    "content_48h_research": ("loop.viral_analyzer.content_48h_research", None),
    "channel_research": ("loop.viral_analyzer.channel_research", None),
    "ChannelResearchConfig": ("loop.viral_analyzer.channel_research.config", "ChannelResearchConfig"),
    "analyze_channel_history": ("loop.viral_analyzer.channel_research.pipeline", "analyze_channel_history"),
    "run_channel_research": ("loop.viral_analyzer.channel_research.pipeline", "run_channel_research"),
    "video_research": ("loop.viral_analyzer.video_research", None),
    "keyword_research": ("loop.viral_analyzer.keyword_research", None),
    "profiling": ("loop.viral_analyzer.profiling", None),
    "utils": ("loop.viral_analyzer.utils", None),
    "DEFAULT_POOLS": ("loop.viral_analyzer.config", "DEFAULT_POOLS"),
    "PoolDefinition": ("loop.viral_analyzer.config", "PoolDefinition"),
    "StorageConfig": ("loop.viral_analyzer.config", "StorageConfig"),
    "TranscriptionConfig": ("loop.viral_analyzer.config", "TranscriptionConfig"),
    "ViralAnalyzerConfig": ("loop.viral_analyzer.config", "ViralAnalyzerConfig"),
    "load_config": ("loop.viral_analyzer.config", "load_config"),
    "fetch_target_reels": ("loop.viral_analyzer.collect", "fetch_target_reels"),
    "classify_pool": ("loop.viral_analyzer.config", "classify_pool"),
    "run_analyzer_pipeline": ("loop.viral_analyzer.content_48h_research.pipeline", "run_analyzer_pipeline"),
    "run_content_48h_research": ("loop.viral_analyzer.content_48h_research.pipeline", "run_content_48h_research"),
    "load_manifest": ("loop.viral_analyzer.video_research.collect", "load_manifest"),
    "purge_expired_videos": ("loop.viral_analyzer.video_research.collect", "purge_expired_videos"),
    "register_video": ("loop.viral_analyzer.video_research.collect", "register_video"),
    "download_video_stream": ("loop.viral_analyzer.utils", "download_video_stream"),
    "research_single_reel": ("loop.viral_analyzer.video_research.pipeline", "research_single_reel"),
    "research_reels": ("loop.viral_analyzer.video_research.pipeline", "research_reels"),
    "analyze_video_structure": ("loop.viral_analyzer.video_research.pipeline", "analyze_video_structure"),
    "heuristic_video_analyses": ("loop.viral_analyzer.video_research.pipeline", "heuristic_video_analyses"),
    "GlasserTranscriber": ("loop.viral_analyzer.video_research.transcriber", "GlasserTranscriber"),
    "LocalTranscriber": ("loop.viral_analyzer.video_research.transcriber", "LocalTranscriber"),
    "UnifiedTranscriber": ("loop.viral_analyzer.video_research.transcriber", "UnifiedTranscriber"),
    "extract_audio_ffmpeg": ("loop.viral_analyzer.utils", "extract_audio_ffmpeg"),
    "fetch_reel_transcript": ("loop.viral_analyzer.video_research.transcriber", "fetch_reel_transcript"),
    "fetch_top_reels_transcripts": ("loop.viral_analyzer.video_research.transcriber", "fetch_top_reels_transcripts"),
    "transcribe_reels_glasser": ("loop.viral_analyzer.video_research.transcriber", "transcribe_reels_glasser"),
    "transcribe_reels_local": ("loop.viral_analyzer.video_research.transcriber", "transcribe_reels_local"),
    "expand_keyword": ("loop.viral_analyzer.keyword_research.collect", "expand_keyword"),
    "search_platform": ("loop.viral_analyzer.keyword_research.pipeline", "search_platform"),
    "run_viral_video_search": ("loop.viral_analyzer.keyword_research.pipeline", "run_viral_video_search"),
    "hashtag_research": ("loop.viral_analyzer.hashtag_research", None),
    "search_platform_hashtags": ("loop.viral_analyzer.hashtag_research", "search_platform_hashtags"),
    "run_hashtag_research": ("loop.viral_analyzer.hashtag_research", "run_hashtag_research"),
    "inflow_research": ("loop.viral_analyzer.inflow_research", None),
    "collect_channel_inflow": ("loop.viral_analyzer.inflow_research", "collect_channel_inflow"),
    "analyze_inflow": ("loop.viral_analyzer.inflow_research", "analyze_inflow"),
    "run_inflow_research": ("loop.viral_analyzer.inflow_research", "run_inflow_research"),
    "celebrity_research": ("loop.viral_analyzer.celebrity_research", None),
    "CelebritySpec": ("loop.viral_analyzer.celebrity_research", "CelebritySpec"),
    "CelebrityResearchConfig": ("loop.viral_analyzer.celebrity_research", "CelebrityResearchConfig"),
    "load_celebrities_config": ("loop.viral_analyzer.celebrity_research", "load_celebrities_config"),
    "run_celebrity_research": ("loop.viral_analyzer.celebrity_research", "run_celebrity_research"),
    "enrichment": ("loop.viral_analyzer.collect.enrichment", None),
    "enrich_creators": ("loop.viral_analyzer.collect.enrichment", "enrich_creators"),
    "enrich_items": ("loop.viral_analyzer.collect.enrichment", "enrich_items"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_path, attr = target
    mod = importlib.import_module(mod_path)
    value = mod if attr is None else getattr(mod, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
