"""Profile Research Engine: 48h creator/channel scraper, 5-pool classification, and runner."""

from loop.viral_analyzer.research.content_48h.collect import (
    fetch_target_reels,
)
from loop.viral_analyzer.research.content_48h.config import (
    DEFAULT_POOLS,
    PoolDefinition,
    StorageConfig,
    TranscriptionConfig,
    ViralAnalyzerConfig,
    load_config,
)
from loop.viral_analyzer.research.content_48h.pipeline import (
    classify_pool,
    run_analyzer_pipeline,
    run_content_48h_research,
)

__all__ = [
    "DEFAULT_POOLS",
    "PoolDefinition",
    "StorageConfig",
    "TranscriptionConfig",
    "ViralAnalyzerConfig",
    "classify_pool",
    "fetch_target_reels",
    "load_config",
    "run_analyzer_pipeline",
    "run_content_48h_research",
]
