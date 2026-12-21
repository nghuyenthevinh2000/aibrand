"""Facade re-exporting consolidated CDP & Facebook Reels collectors plus offline snapshot loader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from loop.viral_analyzer.collect.cdp import (
    CDPClient,
    _CDPWebSocket,
    _ensure_browser,
    detect_auth_or_challenge,
)
from loop.viral_analyzer.collect.facebook.cdp_reels import (
    _dom_snapshot,
    _extract_count_field,
    _extract_dom_reel_counts,
    _extract_fb_story_video_id,
    _extract_hashtags,
    _looks_like_video_node,
    _merge_reel_record,
    _pick_audio,
    _pick_author,
    _pick_text,
    enrich_reels_via_cdp as enrich_candidates_via_cdp,
    extract_reels_from_graphql,
    fetch_inflow_via_cdp as collect_channel_inflow,
)


def load_snapshots_from_path(path: Path) -> List[Dict[str, Any]]:
    """Load channel captures from a JSON file or a directory of snapshot JSON files."""
    target = Path(path)
    if target.is_dir():
        captures: List[Dict[str, Any]] = []
        for file_path in sorted(target.glob("*.json")):
            data = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "reels" in data:
                captures.append(data)
        return captures

    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict):
        if isinstance(data.get("channels"), list):
            return [d for d in data["channels"] if isinstance(d, dict)]
        if "reels" in data:
            return [data]
    raise ValueError(f"Unrecognized snapshot JSON structure in {target}")


__all__ = [
    "CDPClient",
    "_CDPWebSocket",
    "_dom_snapshot",
    "_ensure_browser",
    "_extract_count_field",
    "_extract_dom_reel_counts",
    "_extract_fb_story_video_id",
    "_extract_hashtags",
    "_looks_like_video_node",
    "_merge_reel_record",
    "_pick_audio",
    "_pick_author",
    "_pick_text",
    "collect_channel_inflow",
    "detect_auth_or_challenge",
    "enrich_candidates_via_cdp",
    "extract_reels_from_graphql",
    "load_snapshots_from_path",
]
