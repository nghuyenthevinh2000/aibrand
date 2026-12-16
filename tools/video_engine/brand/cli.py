"""CLI for `python -m tools.video_engine brand`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import (
    enforce_edit_config,
    enforce_generation_config,
    load_brand_config,
    validate_brand_config,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="video_engine brand", description="Video brand configuration tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate a brand config JSON")
    p_val.add_argument("brand_json", type=Path)

    p_show = sub.add_parser("show", help="Print normalized brand config JSON")
    p_show.add_argument("brand_json", type=Path)

    p_apply = sub.add_parser("apply", help="Apply brand config to an edit or generation config")
    p_apply.add_argument("--brand", type=Path, required=True)
    p_apply.add_argument("--mode", choices=["edit", "generate"], required=True)
    p_apply.add_argument("--config", type=Path, required=True)
    p_apply.add_argument("--out", type=Path, default=None)

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "validate":
        brand = load_brand_config(args.brand_json)
        errors = validate_brand_config(brand)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"OK: {args.brand_json}")
        return 0

    if args.cmd == "show":
        brand = load_brand_config(args.brand_json)
        print(json.dumps(brand, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "apply":
        brand = load_brand_config(args.brand)
        cfg = json.loads(args.config.read_text(encoding="utf-8"))
        out_cfg = (
            enforce_edit_config(cfg, brand)
            if args.mode == "edit"
            else enforce_generation_config(cfg, brand)
        )
        rendered = json.dumps(out_cfg, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
            print(f"Saved: {args.out}")
        else:
            print(rendered, end="")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
