"""CLI for `python -m tools.video_engine edit`."""

from __future__ import annotations

import argparse
import runpy
import sys
from pathlib import Path
from typing import Sequence

EDIT_DIR = Path(__file__).resolve().parent


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="video_engine edit", description="Video editing techniques")
    parser.add_argument(
        "technique",
        choices=["effects", "normalize", "lighting", "lip-sync", "surface"],
        help="Editing technique to run",
    )
    parser.add_argument("args", nargs=argparse.REMAINDER, help="Arguments passed to the technique CLI")
    parsed = parser.parse_args(list(argv) if argv is not None else None)

    rest = list(parsed.args)
    if parsed.technique == "surface":
        from .surface import cli as surface_cli

        return surface_cli.main(rest)

    if parsed.technique == "effects":
        old_argv = sys.argv
        try:
            sys.argv = [str(EDIT_DIR / "effect_editor.py"), *rest]
            runpy.run_path(str(EDIT_DIR / "effect_editor.py"), run_name="__main__")
        finally:
            sys.argv = old_argv
        return 0

    old_argv = sys.argv
    try:
        sys.argv = [f"video_engine edit {parsed.technique}", *rest]
        if parsed.technique == "normalize":
            from . import normalize

            normalize.main()
        elif parsed.technique == "lighting":
            from . import match_lighting

            match_lighting.main()
        elif parsed.technique == "lip-sync":
            from . import track_lip_movement

            track_lip_movement.main()
    finally:
        sys.argv = old_argv
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
