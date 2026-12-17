"""CLI for `python -m tools.video_engine analyze`."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Sequence

from tools.video_engine import REPO_ROOT

from .reel import analyze_reference_reel, probe_video

REA_BIN = REPO_ROOT / "local" / "rea-video" / ".venv" / "bin" / "rea-video"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="video_engine analyze", description="Video analysis tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_reel = sub.add_parser("reel", help="Download and analyze a reference reel URL or local MP4")
    p_reel.add_argument("url_or_path")
    p_reel.add_argument("--model", default="gemini-3.5-flash-lite")

    p_probe = sub.add_parser("probe", help="Inspect video metadata via ffprobe")
    p_probe.add_argument("video", type=Path)

    p_rea = sub.add_parser("rea", help="Forward arguments to local rea-video CLI")
    p_rea.add_argument("rea_args", nargs=argparse.REMAINDER)

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "reel":
        analyze_reference_reel(args.url_or_path, analysis_model=args.model)
        return 0
    if args.cmd == "probe":
        print(json.dumps(probe_video(args.video), indent=2))
        return 0
    if args.cmd == "rea":
        if not REA_BIN.exists():
            raise FileNotFoundError(
                f"rea-video not installed at {REA_BIN}. Install with: "
                "uv pip install --python local/rea-video/.venv/bin/python -e \"tools/video_engine/analyze/rea-video[ocr,asr]\""
            )
        subprocess.run([str(REA_BIN), *args.rea_args], check=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
