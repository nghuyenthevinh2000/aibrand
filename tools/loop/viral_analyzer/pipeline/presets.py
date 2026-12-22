"""Swappable Lego pipeline presets."""

from __future__ import annotations

from typing import Dict, List, Sequence, Union

StepSpec = Union[str, Sequence[str]]

PRESETS: Dict[str, List[StepSpec]] = {
    "creator_to_outlier": [["saved"], "content_7d", "outlier"],
    "creator_to_video": [["saved"], "content_7d", "video"],
    "channel_to_video": [["saved"], "channel", "video"],
    "full_flow": [["saved"], "content_7d", "outlier", "video"],
    "page_1_clipping": [["celebrity", "inflow", "keyword", "saved"], "content_7d", "outlier", "video"],
    "page_2_ai_teaching": [["inflow", "saved"], "content_7d", "outlier"],
    "keyword_trend_7d_to_keyword": ["keyword_trend_7d", "keyword"],
    "keyword_trend_7d_to_creators": ["keyword_trend_7d", "keyword", "creator_discovery"],
}


def resolve_steps(preset_or_steps: Union[str, Sequence[StepSpec]]) -> List[StepSpec]:
    """Resolve a preset name or explicit step list into normalized pipeline steps."""
    if isinstance(preset_or_steps, str):
        if preset_or_steps in PRESETS:
            return list(PRESETS[preset_or_steps])
        return [s.strip() for s in preset_or_steps.split(",") if s.strip()]
    return list(preset_or_steps)
