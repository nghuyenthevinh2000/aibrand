"""Research bricks grouped under ``loop.viral_analyzer.research`` with typed contracts."""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional, Tuple

from loop.viral_analyzer.research.contracts import (
    ContentItem,
    CreatorRef,
    PipelineState,
    StageResult,
    TIME_RANGES,
    TimeRange,
    normalize_time_range,
)

_SUBMODULES: Dict[str, Tuple[str, Optional[str]]] = {
    "celebrity": ("loop.viral_analyzer.research.celebrity", None),
    "inflow": ("loop.viral_analyzer.research.inflow", None),
    "keyword": ("loop.viral_analyzer.research.keyword", None),
    "keyword_trend_7d": ("loop.viral_analyzer.research.keyword_trend_7d", None),
    "creator_discovery": ("loop.viral_analyzer.research.creator_discovery", None),
    "hashtag": ("loop.viral_analyzer.research.hashtag", None),
    "saved": ("loop.viral_analyzer.research.saved", None),
    "content_48h": ("loop.viral_analyzer.research.content_48h", None),
    "channel": ("loop.viral_analyzer.research.channel", None),
    "outlier": ("loop.viral_analyzer.research.outlier", None),
    "video": ("loop.viral_analyzer.research.video", None),
}

__all__ = [
    "ContentItem",
    "CreatorRef",
    "PipelineState",
    "StageResult",
    "TIME_RANGES",
    "TimeRange",
    "normalize_time_range",
    *_SUBMODULES.keys(),
]


def __getattr__(name: str) -> Any:
    target = _SUBMODULES.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_path, attr = target
    mod = importlib.import_module(mod_path)
    value = mod if attr is None else getattr(mod, attr)
    globals()[name] = value
    return value
