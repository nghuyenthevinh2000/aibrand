"""CLI entrypoint for ``loop.viral_analyzer.research.saved``."""

from __future__ import annotations

import argparse
import json

from loop.viral_analyzer.research.saved.pipeline import DEFAULT_CREATORS_DB, run_saved_research


def main() -> int:
    parser = argparse.ArgumentParser(description="Load saved creators/items from local research DB")
    parser.add_argument("--creators-db", default=str(DEFAULT_CREATORS_DB))
    parser.add_argument("--page", default=None)
    parser.add_argument("--content-line", default=None)
    parser.add_argument("--include-inactive", action="store_true")
    args = parser.parse_args()
    res = run_saved_research({
        "creators_db": args.creators_db,
        "page_id": args.page,
        "content_line": args.content_line,
        "include_inactive": args.include_inactive,
    })
    print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
