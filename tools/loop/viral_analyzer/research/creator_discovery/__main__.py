"""Standalone CLI for `creator_discovery` (`python3 -m loop.viral_analyzer.research.creator_discovery`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence

from loop.viral_analyzer.research.creator_discovery import discover_creators_from_contents


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.research.creator_discovery",
        description="Discover and relevance-filter creators from collected contents and a keyword.",
    )
    parser.add_argument("--keyword", required=True, help="Target keyword for relevance scoring")
    parser.add_argument("--contents", required=True, help="Path to JSON file containing list, reels, or items")
    parser.add_argument("--no-top-videos", action="store_false", dest="enrich_top_videos", default=True, help="Skip MP4/ffmpeg thumbnail extraction")
    parser.add_argument("--no-relevance", action="store_false", dest="analyze_relevance", default=True, help="Skip creator relevance scoring")
    parser.add_argument("--min-relevance", type=int, default=50, help="Minimum relevance_score (default: 50)")
    parser.add_argument("--run-dir", default="local/app-runs/creator_discovery", help="Working directory")
    parser.add_argument("--out", default=None, help="Optional JSON output path")
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.contents).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        contents = raw
    elif isinstance(raw, dict):
        contents = raw.get("reels") or raw.get("items") or (raw.get("stage") or {}).get("items") or []
    else:
        contents = []

    res = discover_creators_from_contents(
        contents,
        args.keyword,
        run_dir=Path(args.run_dir),
        enrich_top_videos=args.enrich_top_videos,
        analyze_relevance=args.analyze_relevance,
        min_relevance_score=args.min_relevance,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"keyword": res["keyword"], "total_creators": res["total_creators"], "filtered_out_count": res["filtered_out_count"], "reels": len(res["reels"])}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
