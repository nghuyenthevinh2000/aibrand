"""CLI for `python -m tools.video_engine motion`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from . import list_templates, load_template


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="video_engine motion", description="Motion & template library")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List available templates and Opus motions")
    p_list.add_argument("--no-opus", action="store_true", help="Exclude Opus Motion Library entries")
    p_list.add_argument("--extra-dir", action="append", default=[], help="Additional template directory")
    p_list.add_argument("--query", default="", help="Filter by substring")

    p_show = sub.add_parser("show", help="Show a template or Opus motion entry")
    p_show.add_argument("name")
    p_show.add_argument("--extra-dir", action="append", default=[])

    p_res = sub.add_parser("resolve", help="Load a template with optional brand enforcement")
    p_res.add_argument("name")
    p_res.add_argument("--brand", type=Path, default=None)
    p_res.add_argument("--extra-dir", action="append", default=[])

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "list":
        items = list_templates(extra_dirs=args.extra_dir, include_opus=not args.no_opus)
        q = args.query.strip().lower()
        if q:
            items = [i for i in items if q in i["name"].lower() or q in i["summary"].lower()]
        for item in items:
            print(f"{item['name']}\t[{item['source']}]\t{item['summary']}")
        return 0

    if args.cmd == "show":
        data = load_template(args.name, extra_dirs=args.extra_dir)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "resolve":
        data = load_template(args.name, brand=args.brand, extra_dirs=args.extra_dir)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
