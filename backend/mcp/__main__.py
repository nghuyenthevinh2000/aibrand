"""Stdio entrypoint for running `python -m backend.mcp`."""

from __future__ import annotations

import logging
from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.mcp.tools import build_server


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="[aibrand-mcp] %(levelname)s %(name)s: %(message)s",
    )
    build_server().run_stdio()


if __name__ == "__main__":
    main()
