"""CLI entrypoint for ``loop.viral_analyzer.pipeline``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict

from loop.viral_analyzer.pipeline.presets import PRESETS, resolve_steps
from loop.viral_analyzer.pipeline.registry import list_steps
from loop.viral_analyzer.pipeline.runner import DEFAULT_PROGRESS_PATH, run_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Composable Lego Viral Analyzer Pipeline")
    parser.add_argument("--list", action="store_true", help="List available steps and presets")
    parser.add_argument("--preset", default=None, help="Preset flow name")
    parser.add_argument("--steps", default=None, help="Comma-separated step names (e.g. saved,content_48h,outlier,video)")
    parser.add_argument("--config", default=None, help="Optional JSON file mapping step -> config dict")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved steps without running")
    parser.add_argument("--out", default=None, help="Optional output JSON path")
    parser.add_argument("--progress-file", default=str(DEFAULT_PROGRESS_PATH), help="Live progress JSON path (or 'none')")
    args = parser.parse_args()

    if args.list:
        print(json.dumps({"steps": list_steps(), "presets": PRESETS}, indent=2))
        return 0

    spec = args.preset or args.steps or "full_flow"
    steps = resolve_steps(spec)
    if args.dry_run:
        print(json.dumps({"steps": steps}, indent=2))
        return 0

    cfg: Dict[str, Dict[str, Any]] = {}
    if args.config:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))

    prog_path = None if str(args.progress_file).lower() == "none" else Path(args.progress_file)
    state = run_pipeline(steps, config=cfg, progress_path=prog_path, run_name=str(spec))
    payload = state.to_dict()
    if args.out:
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"creators": len(state.creators), "items": len(state.items), "trace": state.stage_outputs.get("_trace")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
