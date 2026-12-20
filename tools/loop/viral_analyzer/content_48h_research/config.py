"""Domain config facade for content_48h_research (re-exports shared viral_analyzer.config)."""

from loop.viral_analyzer.config import (
    DEFAULT_POOLS,
    PoolDefinition,
    StorageConfig,
    TranscriptionConfig,
    ViralAnalyzerConfig,
    classify_pool,
    load_config,
)

__all__ = [
    "DEFAULT_POOLS",
    "PoolDefinition",
    "StorageConfig",
    "TranscriptionConfig",
    "ViralAnalyzerConfig",
    "classify_pool",
    "load_config",
]
