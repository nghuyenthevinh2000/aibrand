"""Video edit module: stackable JSON effects, BT.709 normalization, lighting, lip-sync, and surface/watermark editing."""

from __future__ import annotations

import importlib
from typing import Any

__all__ = [
    "effect_editor",
    "match_lighting",
    "normalize",
    "surface",
    "track_lip_movement",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
