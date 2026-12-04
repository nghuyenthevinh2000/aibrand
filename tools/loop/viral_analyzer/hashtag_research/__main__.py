"""CLI: python3 -m tools.loop.viral_analyzer.hashtag_research"""

import argparse
import json
from pathlib import Path
import sys
from typing import Optional, Sequence

from . import DEFAULT_MIN_VIEWS, run_hashtag_research


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.loop.viral_analyzer.hashtag_research",
        description="Research and rank #hashtags across TikTok and Instagram.",
    )
    parser.add_argument("--keywords", required=True, help="Comma-separated seed keywords (max 3)")
    parser.add_argument("--platforms", default="tiktok,instagram", help="Comma-separated platforms")
    parser.add_argument("--extra-stems", help="Optional comma-separated extra stems (e.g. batdongsan)")
    parser.add_argument("--run-dir", default="local/hashtag-research", help="Cache directory")
    parser.add_argument("--count", type=int, default=20, help="TikTok hashtags per query")
    parser.add_argument("--min-views", type=int, default=DEFAULT_MIN_VIEWS, help="Min combined views/posts filter")
    parser.add_argument("--limit", type=int, default=30, help="Max ranked hashtags to return")
    parser.add_argument("--output", help="Optional JSON output file")
    args = parser.parse_args(argv)

    result = run_hashtag_research(
        keywords=args.keywords,
        run_dir=Path(args.run_dir),
        platforms=[p.strip() for p in args.platforms.split(",") if p.strip()],
        extra_stems=[s.strip() for s in (args.extra_stems or "").split(",") if s.strip()] or None,
        count=args.count,
        min_views=args.min_views,
        limit=args.limit,
    )
    payload = {"ok": not result.get("error"), **result}
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0 if payload["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
