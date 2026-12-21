"""Composable Lego pipeline orchestrator for ``loop.viral_analyzer.research``."""

from loop.viral_analyzer.pipeline.presets import PRESETS, resolve_steps
from loop.viral_analyzer.pipeline.registry import STEP_REGISTRY, get_step, list_steps, register_step
from loop.viral_analyzer.pipeline.runner import run_pipeline

__all__ = [
    "PRESETS",
    "STEP_REGISTRY",
    "get_step",
    "list_steps",
    "register_step",
    "resolve_steps",
    "run_pipeline",
]
