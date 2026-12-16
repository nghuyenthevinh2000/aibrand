"""Unified CLI entrypoint: `python -m tools.video_engine <group> ...`."""

from __future__ import annotations

import argparse
import importlib
from typing import Sequence

_GROUPS = {
    "brand": "tools.video_engine.brand.cli",
    "motion": "tools.video_engine.motion_library.cli",
    "edit": "tools.video_engine.edit.cli",
    "sound": "tools.video_engine.sound.cli",
    "analyze": "tools.video_engine.analyze.cli",
    "generate": "tools.video_engine.generate.cli",
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.video_engine",
        description="Centralized AIBrand video engine",
    )
    parser.add_argument("group", choices=sorted(_GROUPS), help="Function group")
    parser.add_argument("args", nargs=argparse.REMAINDER, help="Subcommand and arguments")
    parsed = parser.parse_args(list(argv) if argv is not None else None)
    mod = importlib.import_module(_GROUPS[parsed.group])
    return mod.main(parsed.args)


if __name__ == "__main__":
    raise SystemExit(main())
