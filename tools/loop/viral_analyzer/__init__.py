"""Standardized Viral Analyzer Engine.

Subpackages:
- ``research``: Independent research bricks (``saved``, ``celebrity``, ``inflow``, ``keyword``, ``hashtag``, ``content_48h``, ``channel``, ``outlier``, ``video``)
- ``pipeline``: Composable Lego orchestrator chaining discovery -> in-depth -> outlier -> video
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional, Tuple

_LAZY_EXPORTS: Dict[str, Tuple[str, Optional[str]]] = {
    "research": ("loop.viral_analyzer.research", None),
    "pipeline": ("loop.viral_analyzer.pipeline", None),
    "run_pipeline": ("loop.viral_analyzer.pipeline", "run_pipeline"),
    "PRESETS": ("loop.viral_analyzer.pipeline", "PRESETS"),
    "saved": ("loop.viral_analyzer.research.saved", None),
    "load_saved_creators": ("loop.viral_analyzer.research.saved", "load_saved_creators"),
    "run_saved_research": ("loop.viral_analyzer.research.saved", "run_saved_research"),
    "content_48h_research": ("loop.viral_analyzer.research.content_48h", None),
    "channel_research": ("loop.viral_analyzer.research.channel", None),
    "ChannelResearchConfig": ("loop.viral_analyzer.research.channel.config", "ChannelResearchConfig"),
    "analyze_channel_history": ("loop.viral_analyzer.research.channel.pipeline", "analyze_channel_history"),
    "run_channel_research": ("loop.viral_analyzer.research.channel.pipeline", "run_channel_research"),
    "video_research": ("loop.viral_analyzer.research.video", None),
    "keyword_research": ("loop.viral_analyzer.research.keyword", None),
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
    "run_analyzer_pipeline": ("loop.viral_analyzer.research.content_48h.pipeline", "run_analyzer_pipeline"),
    "run_content_48h_research": ("loop.viral_analyzer.research.content_48h.pipeline", "run_content_48h_research"),
    "load_manifest": ("loop.viral_analyzer.research.video.collect", "load_manifest"),
    "purge_expired_videos": ("loop.viral_analyzer.research.video.collect", "purge_expired_videos"),
    "register_video": ("loop.viral_analyzer.research.video.collect", "register_video"),
    "download_video_stream": ("loop.viral_analyzer.utils", "download_video_stream"),
    "research_single_reel": ("loop.viral_analyzer.research.video.pipeline", "research_single_reel"),
    "research_reels": ("loop.viral_analyzer.research.video.pipeline", "research_reels"),
    "analyze_video_structure": ("loop.viral_analyzer.research.video.pipeline", "analyze_video_structure"),
    "heuristic_video_analyses": ("loop.viral_analyzer.research.video.pipeline", "heuristic_video_analyses"),
    "GlasserTranscriber": ("loop.viral_analyzer.research.video.transcriber", "GlasserTranscriber"),
    "LocalTranscriber": ("loop.viral_analyzer.research.video.transcriber", "LocalTranscriber"),
    "UnifiedTranscriber": ("loop.viral_analyzer.research.video.transcriber", "UnifiedTranscriber"),
    "extract_audio_ffmpeg": ("loop.viral_analyzer.utils", "extract_audio_ffmpeg"),
    "fetch_reel_transcript": ("loop.viral_analyzer.research.video.transcriber", "fetch_reel_transcript"),
    "fetch_top_reels_transcripts": ("loop.viral_analyzer.research.video.transcriber", "fetch_top_reels_transcripts"),
    "transcribe_reels_glasser": ("loop.viral_analyzer.research.video.transcriber", "transcribe_reels_glasser"),
    "transcribe_reels_local": ("loop.viral_analyzer.research.video.transcriber", "transcribe_reels_local"),
    "expand_keyword": ("loop.viral_analyzer.research.keyword.collect", "expand_keyword"),
    "search_platform": ("loop.viral_analyzer.research.keyword.pipeline", "search_platform"),
    "run_viral_video_search": ("loop.viral_analyzer.research.keyword.pipeline", "run_viral_video_search"),
    "hashtag_research": ("loop.viral_analyzer.research.hashtag", None),
    "search_platform_hashtags": ("loop.viral_analyzer.research.hashtag", "search_platform_hashtags"),
    "run_hashtag_research": ("loop.viral_analyzer.research.hashtag", "run_hashtag_research"),
    "inflow_research": ("loop.viral_analyzer.research.inflow", None),
    "collect_channel_inflow": ("loop.viral_analyzer.research.inflow", "collect_channel_inflow"),
    "analyze_inflow": ("loop.viral_analyzer.research.inflow", "analyze_inflow"),
    "run_inflow_research": ("loop.viral_analyzer.research.inflow", "run_inflow_research"),
    "celebrity_research": ("loop.viral_analyzer.research.celebrity", None),
    "outlier_research": ("loop.viral_analyzer.research.outlier", None),
    "CelebritySpec": ("loop.viral_analyzer.research.celebrity", "CelebritySpec"),
    "CelebrityResearchConfig": ("loop.viral_analyzer.research.celebrity", "CelebrityResearchConfig"),
    "load_celebrities_config": ("loop.viral_analyzer.research.celebrity", "load_celebrities_config"),
    "run_celebrity_research": ("loop.viral_analyzer.research.celebrity", "run_celebrity_research"),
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
