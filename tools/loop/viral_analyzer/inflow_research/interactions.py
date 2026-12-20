"""Browser CDP interaction facade (delegates to collect.facebook.interactions)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence

from loop.viral_analyzer.collect.facebook.interactions import (
    follow_page_via_cdp as follow_page_on_channel,
    follow_pages_via_cdp as follow_pages,
    like_reel_via_cdp as like_reel_on_channel,
    like_reels_via_cdp as like_reels,
)
from loop.viral_analyzer.inflow_research.config import (
    InflowConfig,
    load_channels_config,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.inflow_research.interactions",
        description="Follow target pages or like reels across controlled inflow channels.",
    )
    parser.add_argument("--channels", type=Path, required=True, help="Path to channels JSON config")
    parser.add_argument("--topic", action="append", default=[], help="Filter channels by topic")
    parser.add_argument(
        "--follow",
        nargs="*",
        default=None,
        help="Optional page/profile URLs to follow on all channels (defaults to each channel's `follow_pages`)",
    )
    parser.add_argument(
        "--like",
        nargs="+",
        default=None,
        help="One or more reel URLs to like across all selected channels",
    )
    parser.add_argument("--workers", type=int, default=3, help="Parallel browser workers (default: 3)")
    parser.add_argument("--headless", action="store_true", help="Force headless Chrome")
    args = parser.parse_args(argv)

    channels = load_channels_config(args.channels)
    selected_topics = {t.strip() for raw in (args.topic or []) for t in str(raw).split(",") if t.strip()}
    if selected_topics:
        channels = [c for c in channels if c.topic in selected_topics]
        if not channels:
            parser.error(f"No channels matched --topic {sorted(selected_topics)}.")

    cfg = InflowConfig(
        channels=channels,
        max_workers=max(1, args.workers),
        headless=True if args.headless else None,
    )
    if args.like:
        results = like_reels(channels, {c.channel_id: args.like for c in channels}, cfg)
    else:
        results = follow_pages(channels, args.follow, cfg)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


__all__ = [
    "follow_page_on_channel",
    "follow_pages",
    "like_reel_on_channel",
    "like_reels",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
