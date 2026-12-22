"""Standalone CLI for 7-day dual-platform keyword validation (`python3 -m loop.viral_analyzer.research.keyword_trend_7d`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional, Sequence

from loop.viral_analyzer.research.keyword_trend_7d import VALID_ENGINES, VALID_TIMEFRAMES, run_keyword_trend_7d


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.research.keyword_trend_7d",
        description="Expand a seed keyword and validate 7-day performance across Google Trends and TikTok.",
    )
    parser.add_argument("--keyword", required=True, help="Seed keyword to expand and validate")
    parser.add_argument("--geo", default="VN", help="Country/region code (default: VN)")
    parser.add_argument("--timeframe", default="7d", choices=VALID_TIMEFRAMES, help="Trend window (default: 7d)")
    parser.add_argument("--engine", default="both", choices=VALID_ENGINES, help="Validation engine (default: both)")
    parser.add_argument("--max-rounds", type=int, default=2, help="Max expand <-> validate rounds (default: 2)")
    parser.add_argument("--candidates-per-round", type=int, default=10, help="Candidates per round (default: 10)")
    parser.add_argument("--top-k", type=int, default=3, help="Max trendy keywords to output (default: 3)")
    parser.add_argument("--min-score", type=float, default=50.0, help="Passing threshold: trend_score must be strictly above this value (default: 50.0)")
    parser.add_argument("--language", default=None, help="Language hint (en or vi)")
    parser.add_argument("--agent", default=None, help="Optional ACP agent ID for keyword expansion")
    parser.add_argument("--agent-mode", default=None, choices=("cloud", "acp"), help="Optional LLM mode (default: auto/cloud)")
    parser.add_argument("--model", default=None, help="Optional LLM/ACP model ID")
    parser.add_argument("--run-dir", default="local/research_db/keyword_trend_7d", help="Directory for run artifacts")
    parser.add_argument("--out", default=None, help="Optional JSON output file path")
    args = parser.parse_args(argv)

    result = run_keyword_trend_7d(
        args.keyword,
        run_dir=Path(args.run_dir),
        geo=args.geo,
        timeframe=args.timeframe,
        engine=args.engine,
        max_rounds=args.max_rounds,
        candidates_per_round=args.candidates_per_round,
        top_k=args.top_k,
        min_score=args.min_score,
        language=args.language,
        agent_id=args.agent,
        model=args.model,
        agent_mode=args.agent_mode,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
