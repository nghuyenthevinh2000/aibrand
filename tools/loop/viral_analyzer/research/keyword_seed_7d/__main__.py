"""Zero-input CLI for 7-day trending seed keyword discovery (`python3 -m loop.viral_analyzer.research.keyword_seed_7d`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence

from loop.viral_analyzer.research.keyword_seed_7d import (
    CATEGORY_PRESETS,
    GOOGLE_CATEGORIES,
    TIKTOK_INDUSTRIES,
    run_keyword_seed_7d,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.research.keyword_seed_7d",
        description="Discover trending seed keywords from SerpApi Google Trends and TikHub TikTok Trends.",
    )
    parser.add_argument("--geo", default="VN", help="Country code for both platforms (default: VN)")
    parser.add_argument("--hours", type=int, default=168, choices=(4, 24, 48, 168), help="Google Trends window in hours (default: 168)")
    parser.add_argument("--time-range", type=int, default=7, choices=(7, 30, 90), help="TikTok Trends window in days (default: 7)")
    parser.add_argument("--limit", type=int, default=20, help="Max items per platform (default: 20)")
    parser.add_argument("--category", default=None, choices=sorted(CATEGORY_PRESETS), help="Unified category preset slug")
    parser.add_argument("--list-categories", action="store_true", help="Print category presets and platform ID maps, then exit")
    parser.add_argument("--category-id", type=int, default=None, help="Optional Google Trends category_id (overrides --category)")
    parser.add_argument("--industry-id", type=int, default=None, help="Optional TikTok Creative Center industry_id (overrides --category)")
    parser.add_argument("--hl", default="vi", help="Google Trends language code (default: vi)")
    parser.add_argument("--all-inactive", action="store_true", help="Include ended Google Trends topics")
    parser.add_argument("--run-dir", default="local/research_db/keyword_seed_7d", help="Directory for run artifacts")
    parser.add_argument("--out", default=None, help="Optional JSON output file path")
    parser.add_argument("--no-save", action="store_true", help="Do not write run artifacts to disk")
    args = parser.parse_args(argv)

    if args.list_categories:
        print(json.dumps({
            "presets": {k: {"google_category_id": g, "tiktok_industry_id": t} for k, (g, t) in sorted(CATEGORY_PRESETS.items())},
            "google_categories": GOOGLE_CATEGORIES,
            "tiktok_industries": TIKTOK_INDUSTRIES,
        }, ensure_ascii=False, indent=2))
        return 0

    result = run_keyword_seed_7d(
        geo=args.geo,
        hours=args.hours,
        time_range=args.time_range,
        limit=args.limit,
        category=args.category,
        category_id=args.category_id,
        industry_id=args.industry_id,
        only_active=not args.all_inactive,
        hl=args.hl,
        run_dir=Path(args.run_dir),
        save_run=not args.no_save,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
