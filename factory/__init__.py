"""Batch content factory for multi-page brand templates, inflow research, and video synthesis."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKSPACE = REPO_ROOT / "local" / "factory"
BASE_TEMPLATES_DIR = REPO_ROOT / ".agents" / "skills" / "video-editing" / "scripts" / "video_engine" / "templates"
COMPOSIO_TEMPLATE = REPO_ROOT / "local" / "AI Branding" / "video" / "ai_page_1" / "composio-pitch" / "template.json"


def ensure_tools_on_path() -> None:
    """Add repository tools/ directory to sys.path once for loop.viral_analyzer imports."""
    tools_dir = str(REPO_ROOT / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)


def atomic_write_text(path: Path, text: str) -> Path:
    """Write text atomically via a same-directory temporary file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> Path:
    """Write JSON atomically via a same-directory temporary file."""
    return atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")
