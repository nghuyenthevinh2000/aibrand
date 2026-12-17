"""CLI for `python -m tools.video_engine generate`."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from .generation import print_prompts, run_pipeline, run_self_check

QUALITY_CHOICES = ["360", "360p", "480", "480p"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="video_engine generate",
        description="AI video generation (gemini-omni-1.2-flash / happywan)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Render multi-scene AI video from config JSON")
    p_run.add_argument("config", type=Path)
    p_run.add_argument("--quality", choices=QUALITY_CHOICES, default=None)
    p_run.add_argument("--brand", type=Path, default=None, help="Brand config JSON to enforce")
    p_run.add_argument("--model", default=None, help="Override video model (e.g. happywan, happywan-prime, gemini-omni-1.2-flash)")

    p_prompt = sub.add_parser("prompt", help="Print resolved scene prompts without rendering")
    p_prompt.add_argument("config", type=Path)
    p_prompt.add_argument("--quality", choices=QUALITY_CHOICES, default=None)
    p_prompt.add_argument("--brand", type=Path, default=None)
    p_prompt.add_argument("--model", default=None, help="Override video model")

    sub.add_parser("check", help="Run fast generation self-check")

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "check":
        run_self_check()
        return 0
    if args.cmd == "prompt":
        print_prompts(args.config, quality=args.quality, brand_path=args.brand, model=args.model)
        return 0
    if args.cmd == "run":
        out = run_pipeline(args.config, quality=args.quality, brand_path=args.brand, model=args.model)
        assert out.exists() and out.stat().st_size > 100_000, f"Output check failed: {out}"
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
